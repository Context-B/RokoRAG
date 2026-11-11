# Storage provider contract

The Agent implements read-only directory probing and the agreed presumptive
activation lifecycle for installation prerequisite 7. `WindowsStorageBindingService`
replaces the logging provider, and the host advertises `storage-probe-v1`.
Inventory, file-content streaming, filesystem watches, and stored SMB credentials
are implemented through the interfaces described below.

## Read-only access checks

Sources are read-only from the Agent's perspective. Probes must not create test
files, modify source contents, or require write access. Checks run under the
configured runtime/authentication context so that an installer user's access is
not mistaken for the Agent's access.

The provider checks the drive root type, including network mappings behind drive
letters, and attempts the first directory enumeration step with inaccessible-entry
skipping disabled. Successful enumeration, including an empty directory, returns
`Healthy` / `DIRECTORY_ENUMERATION_SUCCEEDED`. Evidence includes the effective
Windows account, root resource kind, and `enumerationSucceeded`. Root classification
does not attest to the location of every descendant or reparse-point target.
This check does not open arbitrary files or prove their content is readable;
individual file reads need their own permission/error handling.

Local paths and UNC/service-visible mapped drives use the Agent account.
`StoredCredential` uses the credential broker and a Windows SMB connection. Missing
or rejected credentials return `CREDENTIAL_REQUIRED` or `CREDENTIAL_REJECTED`.
An SMB `ServiceContext` probe that receives access denied retries using the source
credential binding; it does not guarantee that the original context is retained. Other reasons include `ROOT_UNAVAILABLE`, `PROVIDER_PATH_MISMATCH`,
`ACCESS_DENIED`, `PATH_NOT_FOUND`, and `IO_ERROR`.

Listing sources returns configuration without probing storage. An explicit probe
performs a fresh access check and returns its result and observation timestamp.
There is no cache of completed probe results in the Agent. Clients may retain
results and decide when to request another check.
Get/List responses have `status: null`; lifecycle and any activation failure reason
are source metadata, not a cached probe result. The existing gRPC source descriptor
reports access as unverified when no fresh probe evidence is available.

## One outstanding probe per source

Allow at most one outstanding access probe per source. Concurrent requests for
that source share the existing operation; different sources can proceed
independently. Expected source counts are small, so a global single-probe gate or
a separate helper process is not required by this design.
Synchronous Windows I/O runs on a dedicated worker per outstanding probe so a
stalled share does not consume an ASP.NET thread-pool worker.

Each caller waits up to five seconds. A caller timeout ends that caller's wait,
not the underlying synchronous Windows filesystem call. The Agent keeps tracking
the operation until Windows finishes, even if every waiting caller has timed out.
Further requests join that operation instead of starting additional blocked calls.
One caller's cancellation must not cancel another caller's wait.

After the underlying operation completes, deliver its result to remaining waiters
and discard the in-progress entry. The next request starts a fresh probe. A late
completion is not retained as a reusable probe-result cache. Distinguish timeout
from definitive errors such as access denied or a missing path.

## Presumptive activation lifecycle

| State | Meaning |
|---|---|
| `Inactive` | No activation has been requested, or the source was explicitly deactivated. |
| `Pending` | An activation attempt is still in progress. |
| `Active` | Activation established access and the required read-only checks succeeded. |
| `Failed` | An activation attempt completed unsuccessfully, with a reason available to the caller. |

Activation and retry follow these transitions:

```text
Inactive -> Pending -> Active
Inactive -> Pending -> Failed
Failed   -> Pending -> Active
Failed   -> Pending -> Failed
```

Enter `Pending` when activation is accepted. Persist `Active` only after access
has actually been established and the required checks have succeeded, for both
local and network resources. A definitive activation error moves to `Failed`;
it must not appear as intentional inactivity.

If the caller's five-second wait expires while Windows is still working, return
the timeout and leave activation `Pending`. A later success can complete the
transition to `Active`; a later definitive error moves it to `Failed`. An explicit
probe without an activation request does not itself activate a source.

Explicit deactivation moves a source to `Inactive`. Late completion from an older
activation attempt must not reactivate a deactivated source or override a newer
attempt or configuration. Deactivation does not imply that Windows has stopped
the outstanding call; retain its per-source slot until that call finishes.
While a canceled activation is still finishing, a new activation is rejected with
a precondition error. Connection properties cannot change during an outstanding
probe or while active; edits during `Pending` are rejected. These rules and source
revision checks prevent an old result from applying to a changed configuration.

Loss of access after successful activation is a health condition, distinct from
failure of an initial activation attempt. A caller timeout likewise does not by
itself establish activation failure.

The existing `Removed` tombstone remains separate from these four operational
states. Removal must also prevent late activation completion from restoring a
source. Runtime source state is an in-memory projection of PostgreSQL configuration.
After restart, file access remains unavailable until the paired application hydrates
its watched-root snapshot. Legacy `agent-state.json` is read once for migration and
removed after successful hydration; it is not the current persistence contract.
Desired-active sources are probed after hydration. Late probe completion cannot
undo deactivation or removal.


## Local management authorization and installer flow

Storage management endpoints at `/management/api/v1/storage-sources` require
HTTPS plus a process-lifetime bearer token. The Agent generates this random token
in memory and exposes it only through `RokoRAG.Agent.StorageAccess.<process-id>`, a
read-only Windows pipe. Its ACL permits the runtime account, SYSTEM, and elevated
local administrators; network access is denied. The public identity pipe never
exposes this token, and pairing does not grant this local administration authority.

Clients verify the pipe server PID against the selected Agent executable and
runtime/service identity before reading its JSON response (`protocol_version`,
`process_id`, `access_token`). They pin the Agent TLS certificate before sending
`Authorization: Bearer <access_token>`. Never persist or log the token. It changes
on restart. Missing/invalid authorization returns HTTP 401 before storage work runs.

The Python installer requests this authority and lists nonremoved configured
sources to verify that the local storage API is available. No sources configured
is a valid initial installation state. Existing source failures do not block
installation. Preflight does not probe, create, or activate sources; those operations
belong in the RokoRAG console after installation. Console source-management controls
now use the paired-controller interface described below. API connectivity, authorization, or invalid metadata can still block preflight.
This local check does not establish Docker-to-Agent connectivity, which must be
verified from the Docker side after pairing.

Create/update/activate/deactivate/remove remain explicit management operations.
Activation and deactivation accept `expectedSourceRevision`. A five-second
activation timeout returns HTTP 200 with `Pending` and `PROBE_TIMED_OUT` in the
response body; callers must inspect the result rather than equate HTTP 200 with
successful access. Fetch the source to follow its eventual lifecycle transition.

## Paired-controller management

The backend calls the shared Native gateway over private HTTP. Envoy presents the
paired application certificate to Native over HTTPS on 7446. Unpaired or revoked
requests receive HTTP 403 or fail the TLS handshake. Controller paths are rejected
on management and gRPC ports. Local management bearer tokens remain separate.


The paired controller owns desired watched-root configuration. It sends the full
snapshot with `PUT /controller/v1/storage-sources/configuration`, including the
global configuration revision, stable source UUIDs, non-secret connection fields,
per-source revisions, and desired active states. Lower revisions are rejected;
replaying an identical revision is idempotent. A different snapshot at the same
revision is rejected. The Agent keeps this projection only in memory and fails
file access closed until it has been hydrated after startup.

List/get do not probe or cache completed health results. Desired-active roots are
validated asynchronously and move from Pending to Active or Failed without
changing the controller-owned source revision. When an active root becomes
unreadable during file access, the Agent reports Failed at the same revision. The
Console presents this as Disconnected; Reconnect advances the desired revision,
reapplies the same source UUID and settings, and performs a full synchronization
after access is restored.

Pairing grants the application the configured HTTP/gRPC allowlist, including
provider-key operations. Trusted services with gateway access share this authority;
there are no per-service credential restrictions. Console writes require an
administrator session and CSRF checks. No no-auth Console mode is supported.
The gateway holds the runtime application private key; Console does not. See
[registration](registration.md) for request authorization and revocation.


The Console offers NTFS, SMB/UNC, and mapped-drive sources using the Agent account,
with edit, probe, activate/retry, deactivate, and remove controls. Existing Docker
watched folders are preserved. Native folder browsing and content indexing are
enabled for Active sources. Reads use the Agent service account; stored credentials
can establish SMB access as described above.

## Native credential authorization flow

Stored SMB credentials must use a device-authorization-style handoff rather than
web form fields. If reconnect cannot authenticate, the source response uses the
stable reason `CREDENTIAL_REQUIRED`. A paired controller may then create a
short-lived, single-use authorization request scoped to the source UUID. The response contains only an opaque request ID, a short user code, an
expiry, and a `rokorag-native:` launch URI.

The installed URI handler starts the Native Agent companion in the interactive
Windows session after an explicit user click. It strictly parses the request ID,
shows the Windows credential dialog, and passes the result to the running service
over a named pipe protected by its Windows ACL. The service validates the outstanding
request before writing the secret to Windows Credential Manager under the Agent
service identity. The controller can poll only a sanitized state: `pending`,
`saving`, `complete`, or `expired`. A request is consumed on success and cannot
be replayed. Cancellation or expiry leaves the source disconnected.

The Console automatically retries reconnect after `complete`; credentials never
cross the controller HTTPS interface or enter RokoRAG, PostgreSQL, browser storage,
HTML, command output, or logs. Request IDs and credential aliases are also omitted
from logs. The protocol handler is registered by Native Agent installation to the
exact installed executable, with the URI passed as one quoted argument. The URI
handler is useful only when the browser runs on the Native host. Otherwise the
Console identifies that host and the administrator opens the Native Agent there,
enters the short user code, and completes the same outstanding request over local
IPC. Credentials never leave the Native host.

The Agent implements this flow as `credential-authorization-v1`, including the
URI command, `--credential-authorization-code` fallback, protected named pipe,
Windows Credential Manager broker, and SMB retry binding. The Console must check
that capability before offering the launch action.

## Watched-folder file access

`POST /controller/v1/storage-sources/{id}/files/{operation}` supports `inspect`,
`folders`, `children`, and `stat`. Requests use `path` relative to the
source (`.` selects its root), plus optional expected `generation` and `identity`.
Reads require Active state and a currently paired TLS certificate. Windows handles
prevent path renames while checking containment; reparse points and alternate data
streams are rejected. Complete inventories are orchestrated in RokoRAG, which stores
watched folders and indexing rules. The Agent does not own those application rules.

One synchronous read per source may remain outstanding after a caller times out.
Directory listings cap at 10,000 entries. File-access contract version 3 streams content
as `application/octet-stream` and supports standard HTTP byte ranges with a strong ETag
validator, so total file size is not limited by one allocation or JSON response. Failed
or incomplete reads never authorize deletion of index data.
RokoRAG retrieves files using the existing paired controller identity in its trusted
processing workers. Active sources expose a bounded filesystem-change event stream;
each event carries only source identity, relative path, event class, sequence, and
observation metadata. The indexer owns durable task dispatch and full reconciliation;
the Agent marks startup, directory, deletion, and watcher-overflow uncertainty so
the indexer can reconcile without expanding directory contents in the stream.
RokoRAG performs inventories only for explicit Sync and Full re-index operations.
The indexer uses the application-authorized `StorageData.ListDirectory` server stream through the shared gateway
for those inventories. The Agent emits each direct child as Windows enumeration
produces it; RokoRAG traverses directories and durably dispatches matching files
without waiting for a directory-sized JSON response.
