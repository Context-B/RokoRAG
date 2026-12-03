# Native sources in Watched Folders

Watched Folders manages Native Agent sources through the RokoRAG backend. RokoRAG
PostgreSQL owns durable, non-secret root configuration and source UUIDs. The Agent
receives the complete desired snapshot during pairing and before later storage
requests, and keeps it only in memory. The Agent continues to own host access,
observed health, runtime state, and credentials. The Console never receives the
controller private key or the local pipe token.

## Operator flow

### First indexing setup

On a new installation, sign in to the Console and choose where to create
embeddings. For local processing, select and download a model. For cloud
processing, add or select a provider and an embedding model. Choose Docling's
extraction options, review the settings, and select **Confirm and test pipeline**.
Setup parses a small test document and checks the embedding dimensions.

After the test passes, add and enable your first Windows location. Verify the
location, then add and verify its watched folder. Save a sync schedule or choose
**Skip for now**, then select **Start full index now**. Signing in again resumes
the unfinished step or shows the running job. A successful full index completes
setup even when the folder is empty. Subsequent syncs and schedules use the
regular **Indexing** page.

### Scheduled Sync

Each folder on **Indexing** has **Schedule Sync** (or **Edit schedule**). Choose
an interval in minutes/hours, a daily/weekly/monthly time, or a standard five-field
cron expression. The dialog previews the next five times in the saved IANA
timezone, initially suggested from the browser. Intervals below ten minutes and
cron expressions that allow such short gaps show an advisory warning; they remain
available. Exactly ten minutes does not trigger the warning.

Schedules can be disabled or removed. Saving anchors intervals to the save time;
it does not immediately start a job. Monthly dates absent from a month and
nonexistent daylight-saving times are skipped; repeated local times run once.
Cron uses the standard OR rule when both day-of-month and weekday are restricted.

The scan worker checks schedules every fifteen seconds, independently of scans.
Occurrences less than one minute late may be submitted; older occurrences are
skipped and advanced to the next future time. No catch-up backlog is retained.
An inactive folder, missing embedding profile, or existing active folder job
prevents that occurrence from starting. The folder shows the last scheduling
outcome/error. Submission errors do not stop subsequent schedule checks.

Schedules are stored in PostgreSQL; RabbitMQ continues to own queued processing.
Migration `020_sync_schedules.sql` adds schedule storage. Rebuild/redeploy the
application, Console, and scan worker. No additional service, host cron setup,
AI model, or Native Agent update is required.

### Manual indexing and folder management

The watched-folder create/edit form owns **Retry failed/partial files on Sync**:
**Every Sync** (default), **After a cooldown** (1–8760 hours, default 24), or
**Only on explicit retry**. Both manual and scheduled Sync use the current folder
policy. Files with changed size or modification time, and files whose previous
attempt fingerprint is unknown, remain eligible. Cooldowns start at the last
failed attempt; deferred scans do not extend them. An abrupt worker exit retains
the attempted fingerprint and uses the attempt start time until failure is recorded.

**Retry failed/partial files now** starts a Sync with a persisted override. It also
processes new/changed files normally; successfully indexed unchanged files are
still skipped. Full re-index always bypasses the policy. Retries of the same
RabbitMQ delivery retain the existing retry budget and are not deferred by this
cross-Sync policy. Deferred files appear as **Retry deferred** in live progress
and contribute to **Other skipped**, not Failed or Unchanged.

Deploy crawl migration `011_sync_retry_policy.sql` and indexing migration
`021_file_retry_state.sql` with the application, Console, and worker rebuilds.
Existing partial attempts are backfilled where metadata is available; older
failures without a fingerprint get another attempt to establish their identity.

Use **Watched folders** to manage sources, folder rules, and inventory. Use the
separate **Indexing** page to run **Sync** or **Full re-index** for an individual
watched folder. Each folder has its own **Cancel** button and retains its latest
job counters after completion and page reloads. Only one job may be active per
folder; other folders can run independently.

The top pipeline totals sum the latest displayed job for each folder, including
finished jobs. They are not lifetime index totals. Live file progress and queue
diagnostics appear once below the folder sections. Job counters refresh every
five seconds while issue details remain open.

**Clear completed counters** clears displayed totals for all completed, failed,
and cancelled jobs. Active jobs, indexed files, and stored job history are
preserved. The cleared state persists across refreshes; starting or resuming a
job displays its counters again. Deployment applies migration `018_clear_counters.sql`.

Result counters distinguish **Unchanged** (an already indexed file matches its
stored metadata or content hash), **No Text** (the parser yielded no
text), and **Other skipped** (the indexing generation was no longer present).
Full re-index bypasses unchanged-file checks. Migration `019_result_counters.sql`
splits historical combined counts where receipts for that scan remain available.

Deployment applies indexing migration `017_folder_jobs.sql`. Historical jobs
with exactly one active folder scope are associated with that folder; jobs with
multiple active folder scopes remain unassigned. If older active jobs overlap
for a folder, only the newest remains active. New indexing requests must specify
one `folder_id`; source-wide and unscoped requests are rejected.

After deploying both releases and completing pairing, open **Watched folders**.
The connection banner confirms authenticated access to the Agent, even when it
has no sources. **Add location** offers local NTFS folders, SMB/UNC shares,
and mapped drives, all using the Agent's Windows account. Mapped drives must be
visible in that account's session; a UNC path is preferable for Windows services.
NFS is unsupported. Stored SMB credentials are supported through the Native
credential authorization flow below.

New locations start **Disabled**. The **Enabled** switch records the administrator's
intent to make a location available. Enabling opens an informational dialog while
the Native Agent checks connectivity; there is no confirmation prompt and no
automatic enrollment of the entire location. Only enabled watched folders already
selected within the location are synchronized. A separate **Status** shows
**Checking connectivity**, **Connected**, or **Connection issue**, with the Agent's
best available failure explanation. The switch remains Enabled after a failed
check, and **Retry connection** is offered. **Test access** is an explicit read-only
probe; it does not enable a disabled location. HTTP 200 alone never means access
succeeded: the UI reads the returned lifecycle and probe result. Disabling
prevents a late connectivity result from reconnecting a location.
**Remove** removes the PostgreSQL configuration and the Agent's in-memory projection,
not the files on disk. Remove its watched folders first.

**Edit** is available for Disabled locations. Disable connected or checking locations
before changing their connection settings. Updates, activation,
deactivation, and removal send the displayed revision. A conflict asks the user
to refresh; the backend does not silently retry a stale mutation.

The source list does not refresh on a timer, including while a source is Pending.
Use **Refresh sources** to check its current state. Saves and other explicit
actions still update their affected lists. An active credential-authorization
dialog continues checking for its response. Native list/get requests read configuration and
do not start probes or cache completed probe results. The existing Native manager
continues to allow one outstanding Windows probe per source, including after the
five-second caller wait expires. Probe results are displayed for that request.

## Request and authorization path

```text
Console administrator -> RokoRAG /crawl/storage-sources
                     -> private HTTP native-gateway
                     -> mutual TLS -> Native port 7446
```

The backend uses `ROKORAG_NATIVE_GATEWAY_URL`. Envoy holds the runtime certificate
and validates Native's pinned identity. Storage operations never redeem pairing
codes or generate replacement identities. Missing pairing, certificate mismatches
and revocation fail visibly rather than returning a misleading empty source list.


The Console forwards its session and CSRF token in request-local backend headers.
Before using the controller identity, the backend verifies the unexpired session
and `rokorag-indexing-admin` role in `admin.console_sessions`; mutations also require the
stored CSRF verifier to match. Development and test deployments cannot bypass
these checks with `no_auth`. Credentials are not forwarded
to unrelated backend operations. Session-validation failures fail closed.

The Agent checks the requesting TLS certificate against its current pairing
repository on every controller request. Revocation therefore blocks subsequent
storage requests. These routes share the storage manager with local management,
but remain separate from `/management/api/v1/storage-sources`: local pipe bearer
tokens do not authorize controller routes, and a paired certificate does not
replace local management authorization. The host accepts controller routes only
through the paired application gateway. Native authenticates the application and enforces its operation allowlist.

The paired controller route accepts a complete desired snapshot and supports list,
get, and explicit access probes. The backend assigns each UUID, persists the full
desired root definition, and advances the global and per-source revisions before
applying the snapshot. Credentials and observed access state remain authoritative
in the Agent.

## Desired root configuration and recovery

The database that owns the index is authoritative for the configuration needed to
find that index's source files. Losing or reinstalling the Native Agent does not
also lose the root identities that existing indexed documents reference.

### Ownership

| Data | Authoritative owner |
|---|---|
| Stable source UUID, display name, source kind and path, non-secret provider settings, desired active state, and desired configuration revision | RokoRAG PostgreSQL |
| Watched folders, include/exclude rules, indexing profiles, document identity, and indexed content | RokoRAG PostgreSQL |
| Access probes, observed health, filesystem sessions and handles, mount generation, file identities, watcher runtime state, and change-event cursors | Native Agent |
| Machine identity and private key, controller pairing records, storage credentials, and protected root-key material | Native Agent and the host OS credential store |

The Agent keeps the root snapshot in memory. Its local registration state retains
machine identity and pairing information, but no root definitions.
Credentials stay in the host OS credential store and never enter PostgreSQL. A
catastrophic Agent loss may therefore require the administrator to enter a
credential again even though the source UUID, watched folders, and index survive.

### Pairing and restart hydration

Pairing has two phases. First, the controller and Agent establish authenticated
trust. Then RokoRAG sends a complete desired-root snapshot over that authenticated
connection. Root paths are not included in the transferable registration package.
The snapshot contains a global configuration revision, stable source UUIDs, paths,
non-secret provider settings, per-source revisions, and desired active states.

The Agent validates the snapshot structure and revision, applies the complete
snapshot atomically, and returns the applied revision and source states. Replaying
identical content at one revision is idempotent; stale or conflicting revisions are
rejected. Pairing is not operationally complete until this exchange succeeds. An
inaccessible root does not invalidate pairing: activation later reports it as
**Disconnected**, and other roots remain available.

An ordinary Agent restart does not require pairing again. RokoRAG reapplies the
current snapshot before every storage operation, so the first request hydrates a
fresh Agent before it can start inventories or file reads. Reinstalling an Agent
and establishing new trust follows the same hydration step and preserves the
original source UUIDs.

### Desired and observed state

| Console state | Meaning |
|---|---|
| **Disabled** | The administrator turned off access to this location. |
| **Checking connectivity** | The Agent is validating access. |
| **Connected** | The location is Enabled and the Agent can access it. |
| **Connection issue** | The location remains Enabled, but the Agent cannot validate access; a reason is shown when available. |

Enabling a location shows a connectivity progress dialog and its outcome. Disabling
it stops tracking selected watched folders until it is enabled again. No confirmation
is needed for this reversible switch. Selecting the location itself never adds the
whole drive or share to the index.
**Sync** is the Console term because the operation reconciles disk state with the
index; **Update** is too ambiguous for this flow.

The native watcher reduces change latency but is not the reliability boundary. A
successful activation or reconnect always starts a complete reconciliation Sync.
Periodic reconciliation remains responsible for convergence after missed events,
watcher overflow, restarts, and disconnections.

### Disconnection, reconnect, and removal

A missing share, unreadable path, DNS failure, authentication failure, removed
mapped drive, or changed mapped-drive target makes a desired-active root
**Disconnected**. RokoRAG preserves its desired configuration, source UUID, watched
folders, and indexed documents. An unavailable inventory is never treated as an
empty inventory and cannot produce absence-based deletes. The Console shows the
reason and last check time and offers:

- **Reconnect**, which reapplies the desired definition and asks the Agent to
  probe or rebind it. Success returns the same source UUID to Active and starts a
  Sync; unchanged files are skipped by normal identity and content checks.
- **Remove**, which explicitly deletes the desired root configuration. If watched
  folders or indexed documents still refer to it, the Console must explain how
  they will be handled and require that choice. Removal never silently purges or
  orphans indexed data.

When reconnect fails because an SMB server requires credentials that the Agent
does not have, the Agent reports the stable reason `CREDENTIAL_REQUIRED`. The
Console displays the failure and asks whether the administrator wants to supply
credentials. It does not render username or password fields. Choosing **Open
Native Agent** starts this device-authorization-style flow:

1. The paired controller asks the Agent for a single-use credential authorization
   request scoped to the source UUID. The Agent returns an opaque request ID, a
   short user code, an `rokorag-native:` launch URI, an expiry time. It returns no credential or credential-store identifier.
2. The browser opens the registered `rokorag-native:` handler only after the user's
   click. The installed Native Agent displays the Windows credential dialog in
   the interactive user's session. Cancel leaves the source Disconnected.
3. The native process submits the credential to the running Agent over its
   authenticated local IPC channel. The Agent verifies the request, stores the
   credential in Windows Credential Manager under its service identity, consumes
   the request, and reports only `pending`, `saving`, `complete`, or `expired`.
4. The Console polls that sanitized status. On `complete`, it automatically retries
   reconnect with the current source revision. A successful access check returns
   the same source UUID to Active and starts the normal Sync.

Authorization requests expire quickly, are bound to the source UUID, and can be consumed only once. Creating a request does not authorize
the browser to submit a secret. The named-pipe ACL limits callers and the request capability is
validated, and request IDs, usernames, passwords, credential aliases, and native
paths are excluded from logs. Reconnect must not treat `ACCESS_DENIED`, an expired
request, a cancelled dialog, or a missing credential as an empty source.

The installer registers the `rokorag-native:` URI handler to the exact installed
Native Agent executable. It quotes the URI as one argument and the Agent accepts
only the credential-authorization command and a strictly parsed opaque request
ID. Registration is part of Native Agent installation or upgrade, not Docker-side
setup. **Open Native Agent** works only when the browser is running on the Native
Agent host. When it is not, the Console tells the administrator to open the Native
Agent on the displayed host and enter the short user code there. The code selects
an outstanding request but does not authorize credential submission without the
Agent's local IPC peer check. Credentials therefore remain on the Native host in
both one-machine and two-machine deployments.

Reconciliation between the database and Agent follows the same ownership rule. A
root present in PostgreSQL but absent from a fresh Agent is reapplied. A different
Agent revision is replaced by the PostgreSQL snapshot. During the coordinated
upgrade, legacy Agent-only roots are imported into PostgreSQL once before the old
JSON file is removed.

If the Docker application and PostgreSQL are lost, the index is also lost and the
sources must be restored from backup or configured and indexed again. This design
specifically protects the more recoverable failure: loss or replacement of the
Native Agent while the Docker database and indexed data remain intact.

## Existing folders and remaining work

A configured source's root is a valid watched scope. Explicit root enrollment uses
the relative path `.` and includes files directly in the root and its descendants,
subject to include/exclude rules and nested scope ownership. Creating or activating
a source does not automatically enroll it. The previous root prohibition belonged
to the mount-container layout and no longer applies. The Native folder picker offers this root alongside its subfolders.

New watched roots use only the Native Agent form. The old Docker storage form,
including username/password selection and credential-secret references, has been
removed. Incomplete pairing or an unavailable Agent prevents submission and shows
an error; it never selects the old creation flow.

The obsolete Local Files configuration was removed. Legacy disconnected source
records may expose reconnect/removal controls; they are not a second active
processing pipeline or an automatic migration target.

## Watching and indexing

Activate a source, add a watched folder (including the root `.` when desired),
and configure include/exclude rules. Start Sync or Full re-index from Indexing.
Manual and scheduled scans publish confirmed RabbitMQ filename tasks directly.
Automatic Native Agent event ingestion is not enabled; its ordering and recovery
contract remains work.

An explicit traversal completion record is separate from discovery completion.
The latter requires all publications confirmed and observations committed.
Only then may scoped deletion reconciliation begin, without waiting for parsing
or embedding. Failed/interrupted traversal cannot imply absence, although valid
file tasks published before failure can still finish.

Controller file routes are `POST /controller/v1/storage-sources/{id}/files/`
`inspect`, `folders`, `children`, and `stat`. Requests contain a relative `path`
(`.` for the root), and optionally the expected `generation` and `identity`.
File content uses an authenticated binary `GET` with a byte `Range` and strong
`If-Match` validator. `configuration` advertises `fileAccessVersion: 3`. Reads require an Active source,
reject traversal/alternate streams and reparse points, hold Windows handles to
prevent rename/delete during access, and recheck source revision. Each source
allows one blocking read at a time; a timed-out caller does not release that slot
until Windows completes. Reads wait up to 30 seconds server-side, and callers may
time out earlier. Directory responses are limited to 10,000 entries. File-access
contract version 3 streams `application/octet-stream` responses directly from a
verified Windows file handle and supports standard HTTP byte ranges, so file size
is not limited by one allocation or JSON response.
Junctions and symbolic links are not followed. Inaccessible ordinary paths fail an inventory instead of silently hiding
files and deleting their index records.

Documents use `/data/rokorag/sources/native/{source-id}/{relative-path}` as logical
identities, not mounted paths. Workers fetch content over pinned mutual TLS into
private temporary files for hashing/parsing and remove those files afterwards.
The content hash is checked again before parsing. Missing files can become deletes
only after source/folder access is verified; a recreated file is not deleted.

## Application identity and configuration recovery

Scan and indexing workers use the shared application gateway. They do not have
separate Native identities or method permissions. Docling and FastEmbed are not
attached to the gateway network and do not acquire host storage credentials.
Host maintenance renews the application credential; the configuration worker does
not forward trust bundles or issue credentials. See [Native pairing](../operate/native-pairing.md).

The `native-configuration-worker` handles runtime configuration synchronization.

The configuration worker responds to Native's retained runtime configuration request after
a restart. It reuses the existing roots and chat pushes, preserving database source
identities, revisions and activation settings. It retries after connectivity returns
and also reasserts configuration after its own restart. Native does not pull desired
configuration from RokoRAG. The Native Agent diagnostic displays recovery status and
pending components; checking that status does not itself trigger hydration. Scans
wait for hydrated roots before traversing the filesystem.

## Live file progress

Indexing displays shared live file progress, capped by configured pipelines,
alongside per-folder job sections and aggregate totals. Stage progress is a
best-effort database projection; it is not a task scheduler or an execution log.
Polling continues while issue details are open. Cancel applies to that folder's
job/run; workers discard its remaining deliveries as they consume them, preserving
other jobs on shared queues and chunks already saved.

The queue accordion shows waiting and in-flight tasks plus throughput per minute.
Throughput counts acknowledgements, including terminal non-indexed outcomes; use
job Indexed totals when measuring successful indexing.

## Parsing and embedding capacity

One runner holds one file delivery and executes its stages directly. Parsing and
embedding services have independently configured capacity; a waiting runner does
not enqueue an intermediate output task. Deployment asks for pipelines (minimum
four) and parser/embedding processors, neither exceeding the pipeline count.
Capacity is distributed across replicas with at most four configured processors
per replica. This does not cap every library's internal CPU thread pool.

Docling and FastEmbed can share a GPU or use separately selected GPUs. Deployment
checks drivers and selects the FastEmbed CPU/GPU image. Docling parsing and OCR
options are supplied through Docker runtime configuration. The hierarchical
chunker is used. A parser timeout bounds requests, and the runner logs exhaustion
of its three-failure budget; making that budget configurable remains work.

A Docling response is temporarily spooled as JSON and decoded incrementally;
plain-text input uses a bounded reader. No database parser handoff or intermediate
RabbitMQ output queue exists. Completed chunks survive partial parsing failures,
but successful identity advances only on completion. Temporary artifact loss is
recovered by retrying source processing. The old workflow-handoff cleanup TODO
no longer applies. Docling's peak RAM and temporary disk still require representative
large-document and container-kill measurements.
