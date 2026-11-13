# Native security auditing

Native records security events in **Event Viewer → Applications and Services Logs → RokoRAG → Audit**. Windows Event Log is the only persistent audit store. There is no application audit database, disk spool, or retry queue. Windows administrators own retention, archives, access, and collection through Windows Event Forwarding or their SIEM.

Coverage includes Native credential RPCs, pairing, certificate lifecycle, identity administration, Console sign-in/out and access denials, protected configuration changes, indexing requests and completion, source-document delivery, and backup creation, delivery and restore. Transport failures rejected before Native receives a request remain Windows/transport diagnostics.

## Required recording

Before a sensitive operation, Native writes an attempt and confirms its UUID is observable in the Windows channel. After the operation it confirms an outcome before returning success or secret material. Confirmation polls for up to two seconds per event; an EventWrite API success alone is insufficient. Windows can return success when no event consumer is recording. See [Microsoft's EventWrite contract](https://learn.microsoft.com/en-us/windows/win32/api/evntprov/nf-evntprov-eventwrite).

- **Attempt cannot be recorded:** credential reads/writes, pairing grants/enrollment, and certificate issuance/renewal are refused with `AUDIT_UNAVAILABLE`.
- **Mutation completed but its outcome cannot be confirmed:** return `AUDIT_OUTCOME_UNCONFIRMED`. State may have changed. Inspect state before retrying; do not assume rollback. Secret responses are withheld.
- **Revocation or identity reset:** remains available during an audit outage. Native attempts both records and reports a warning if confirmation fails.
- **Existing valid identity:** audit readiness is distinct from liveness. Ordinary startup and status remain available. Routine certificate renewal is blocked during an outage; an existing unexpired serving certificate can continue serving. An expired/missing identity still requires repair.

An attempt without an outcome can also indicate a process crash. Windows events and application state are not one atomic transaction. Confirmation proves local observation, not remote collector delivery or protection against a privileged administrator clearing the log.

## Setup and administrator policy

First registration supplies defaults of **256 MiB, overwrite oldest events, automatic archives disabled**. The service account receives channel read/write permission for recording and confirmation, without permission to clear the log. Administrators and SYSTEM retain full access; Event Log Readers can read it.

Setup preserves any existing channel/provider registration and does not reapply enablement, ACLs, capacity, rollover, archive, or file-location defaults on upgrade. Native never changes these settings. Policy conflicts or denied registration produce a warning rather than undoing installation. Fresh identity provisioning cannot proceed without confirmed auditing: setup leaves the service installed and asks the administrator to correct audit configuration and rerun setup. It does not claim Native is ready.

If an administrator changes the service account, permissions must be reviewed explicitly. Setup does not overwrite an existing channel ACL to bypass policy. Keep the registered message resources under the installation parent's AuditResources directory. Setup places them outside the replaceable Native payload so repeat installation does not replace a loaded DLL. Uninstallation does not unregister or clear the audit channel; export events and retain the message resources if readable historical event descriptions are required after removing the installation.

Build Native on Windows with the Windows 10/11 SDK (`mc.exe`, `rc.exe`). Publishing includes `RokoRAG.Audit.man` and `RokoRAG.Agent.Audit.Resources.dll`; customer machines do not need the SDK.

## Check readiness

From an elevated local terminal, use the installed executable:

```powershell
& 'C:\Program Files\RokoRAG\Native\RokoRAG.Agent.Host.exe' --audit-status
Get-WinEvent -ListLog 'RokoRAG/Audit' | Format-List IsEnabled,MaximumSizeInBytes,LogMode,SecurityDescriptor
Get-WinEvent -LogName 'RokoRAG/Audit' -MaxEvents 20 | Format-List TimeCreated,Id,Message
```

`--audit-status` uses the existing authorized local administration pipe. It probes a write under the running Native service account and reports availability, whether sensitive operations are blocked, the last successful confirmation, and a sanitized error category. A successful administrator write alone does not establish service-account readiness.

For failures, check channel registration/enablement, service-account read/write permissions, Event Log service health, disk capacity, and a full retain-without-overwrite log. Follow organizational policy to export/archive or change capacity; Native does not clear the log or relax retention automatically. After repair, repeat `--audit-status`, then retry the intended operation after checking for an earlier partial mutation.

Windows forwarding/archiving is customer-managed. With circular retention, old records are overwritten. With retention and no rollover, a full log blocks sensitive operations. Monitor collector health and capacity accordingly. [Windows wevtutil documentation](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/wevtutil) describes administrator controls.

## Event catalog

Event IDs are stable. Each event contains schema version, event UUID, operation ID, UTC timestamp, Native instance, action, actor, target identifier, outcome, and a fixed reason code. Attempt and outcome share an operation ID. Nested certificate/administration operations have their own IDs. Successful enrollment identifies the verified pairing authorization; successful renewal identifies the controller after proof validation. Attempts with unverified claims remain unauthenticated.

| IDs | Events |
|---|---|
| 1001–1003 | Provider credential store, resolve, status failure |
| 1011–1013 | Encryption key store-once, resolve, status failure |
| 2001–2004 | Pairing code, enrollment, pairing replacement, controller revocation |
| 2010–2012 | Controller certificate renewal, certificate revocation, issuer retirement |
| 2013–2015 | Issuer certificate creation/renewal, serving certificate renewal, controller certificate signing |
| 2020–2021 | Machine identity initialization, explicit identity reset |
| 3001–3003 | Authentication denial, authorization denial, local administration |
| 9001–9005 | Native started, stopped, recording recovered, prior recording outage, explicit readiness probe |

Certificate signing success means signing completed; the enclosing enrollment/renewal outcome establishes completion of the grant. A failed mutation does not promise no partial effects. Expected missing-key status is recorded as unavailable; successful status and ordinary health polling are quiet.

No passwords, provider secrets, TDE key bytes, pairing codes, private keys, raw endpoint URLs, request bodies, or arbitrary exception messages are recorded. Target identifiers are validated UUIDs, certificate identifiers, key purposes, or fixed command names. Invalid identifiers use fixed placeholders. Local administration uses the caller's Windows SID.

Repeated anonymous access denials are aggregated in bounded memory over 30-second windows, with count and first/last occurrence. Identified authorization denials and credential/trust operations are not sampled. Pending aggregates can be lost on process exit or a logging outage. An outage produces an immediate sanitized application error; after recording resumes, Native records the prior outage and recovery. It cannot reconstruct missing events or report a clean shutdown after a crash.

## Readable event format

This implementation writes Windows event version 2: `EventUuid`, JSON `Payload`, and `Description`. General displays the readable description; Details retains the JSON. Existing registrations are preserved rather than migrated. There is no schema-upgrade framework. Reopen Event Viewer after registration changes.

## One-time development reset

The old development registration must be removed once before installing this version. This deliberately uses fresh channel defaults. Preserve the existing identity and pairing files. Do not run the reset repeatedly as an upgrade mechanism.

In administrator PowerShell, stop `RokoRAGNativeAgent` and wait for Stopped. Create a unique permanent recovery directory outside `Native`. Save `wevtutil gl RokoRAG/Audit /f:xml`, provider resource/message paths, and copies of those resources. Export with `wevtutil epl RokoRAG/Audit <recovery>\history.evtx`, then run `wevtutil al <recovery>\history.evtx /l:en-US`. Check each exit code and confirm the archived messages render before unregistering. Abort if preservation fails.

Run checked `wevtutil um` against the installed `RokoRAG.Audit.man`. Retain the old Native directory outside the destination if its root resource DLL is still locked; never delete the recovery directory or the registered old resources. Install the newly built package using normal elevated setup. Fresh registration copies its DLL into a permanent `AuditResources\<SHA256>` directory outside Native and grants the configured service account read/write access.

Require successful `--audit-status`, readable General messages, intact JSON Details, and a pairing audit event. Repeat normal setup without unregistering. Historical events remain in the self-contained archive; live-channel continuity is not assumed. If registration or startup fails, keep Native stopped and inspect the saved configuration and setup output.

## Build verification

`build/build.ps1 -nativeonly` builds the full Release solution, runs its existing tests, and packages the Native release. Include both audit projects, resource manifest/compiler, `AuditLifecycle.cs`, setup helper, and shared `TestAudit.cs` in source control. No experimental audit test harness is required.

## Docker application audit transport

`Audit.Submit` uses the existing private gateway and authenticated application role. `shared.native_audit.NativeAuditClient.submit` accepts caller-generated event/operation UUIDs, action, outcome, reason, and optional target. Actions/reasons are code-like strings of 1–64 characters; targets are identifiers of at most 128 characters. Outcomes are `attempt`, `succeeded`, `failed`, `denied`, or `observed`. Never include credentials, request bodies, or free-form user content.

Native supplies the timestamp and verified controller identity. Event 4001 uses the existing version 2 template, with `origin: docker-application` and `applicationAction` in JSON. Authenticated application callers forward a separate user context through binary gRPC metadata. The controller remains the transport identity; forwarded attribution never grants authorization.

A successful response means Windows retained the event UUID. The client uses a five-second deadline with retries disabled. On timeout or failure, recording may already have occurred: do not retry automatically. There is no audit queue, event database, deduplication or batching.

Setup requires an acknowledged audit event through the generated gateway before loading application images, then checks audit recording from the deployed Console, application and workers before reporting completion. These checks also run on unchanged reinstalls. The gateway allowlist includes `Audit.Submit`; health checks alone cannot prove that audit recording works. A failed audit acknowledgement stops setup without automatically repeating the write.

Follow the reported failure: rejected credentials require pairing repair; denied audit requests require checking gateway routing and application authorization; unavailable Windows recording requires checking the audit channel and Native service-account permissions. Valid pairing is retained. Replacing valid credentials does not repair a missing route. Location actions display sanitized audit errors and retain them while status polling continues.

## User and job attribution

`AuditContext` is immutable and passed explicitly. Console sessions retain the verified issuer, subject, display name and a random audit session UUID. The audit UUID is not a login credential. Internal administration APIs verify the opaque Console session and CSRF token themselves; they do not accept a caller-supplied username as proof of identity. The existing request-header context is reset in `finally`; no additional ambient identity context is introduced.

The session migration expires older sessions because their verified issuer was not retained. Users sign in again after deployment. Job migrations add an initiator snapshot to the existing indexing and backup job records, without creating an audit event store. Scheduled jobs use a system identity; existing jobs with no snapshot report an unavailable initiator. A cancellation request records the cancelling administrator, rather than replacing the original job initiator.

Source-document delivery records the Windows SID resolved by Native alongside the requesting controller. In Personal mode, the account approving a connector and the effective Windows file-access identity are distinct. An approval event identifies the verified approver; a document event identifies the Windows account whose permissions Native checked. Neither event implies the browser saved or opened the document.

Sensitive application mutations require confirmed attempt recording. Outcomes are recorded around the operation itself, before UI error rendering; an HTML response alone is not treated as success. If a completed mutation's outcome cannot be confirmed, the response reports uncertainty and tells the administrator to inspect the result before retrying. Background completion records are attempted after database commits; failures produce diagnostics and do not replay completed work. A process crash between commit and recording can leave an attempt without an outcome.

Backup workers use the existing root-owned application mTLS identity and retain the initiator across package creation and delivery. Host restore records identify the effective host UID; they do not invent a web user. Logout, revocation, cancellation and restore remain possible during recording outages, with diagnostic reporting. Old resources and historical events are unchanged, and no Windows manifest reset is required for this increment.

For a deployed app container, run this through its configured gateway:

```python
import asyncio
from uuid import uuid4
from shared.native_audit import NativeAuditClient

async def probe():
    event_id = str(uuid4())
    result = await NativeAuditClient().submit(
        event_uuid=event_id, operation_uuid=str(uuid4()),
        action="transport.probe", outcome="observed", reason="TRANSPORT_CHECK")
    print(result)

asyncio.run(probe())
```

Look up the returned UUID in RokoRAG/Audit; verify event 4001, General description, and JSON controller attribution. An invalid outcome must return INVALID_ARGUMENT. An unavailable gateway must raise NativeAuditError. The new event ID requires the one-time development registration refresh before the probe; normal setup does not migrate existing manifests.

## Keycloak security history and Windows forwarding

Setup enables authentication/account security events and administrator events in
the `master` and `rokorag` realms. Both histories expire after 90 days. Administrator
request representations are disabled; ordinary successful token refreshes are
excluded. Existing listeners and unrelated realm policy are preserved. Native-disabled
installations retain local Keycloak history without Windows forwarding.

With Native enabled, `keycloak-audit-worker` reads committed history from the pinned
Keycloak 26.7.2 PostgreSQL schema and sends it through the existing `Audit.Submit`
gateway route. It never writes Keycloak tables. This internal schema dependency is
isolated in `shared/keycloak_audit.py`; Keycloak upgrades require the live adapter
check. The worker uses the existing application database access. A future separate
Keycloak database/role must preserve explicitly read-only access to these history,
realm and account-name columns, or replace the adapter.

Delivery receipts store source IDs and confirmation time, not copied event payloads.
A database lock prevents concurrent forwarding. Receipts are committed only after
Native acknowledges both the event UUID and its Keycloak source reference; an older
Native cannot silently discard source metadata. Install matching Native and Docker
packages. No event manifest reset is required; Windows event 4001 remains version 2.

During a Native outage sign-in continues and forwarding backs off, then catches up
from retained history. This is **at-least-once** delivery: an interrupted response or
restored database can produce duplicates with the same deterministic event UUID.
This exception to automatic-retry policy is limited to retained Keycloak events;
existing application audit operations still do not retry. Local-history deletion,
expiry, or database loss cannot be reconstructed. Receipts are removed only when
their original records are gone.

Windows General explains the reported event and separates its original occurrence
time from Native's recording time. Details includes source realm, action, account
references and allowed resource identifiers. A displayed account name is its name
at forwarding time, not a claim about its historical name. Failed sign-ins do not
prove the attempted user's identity. Raw detail JSON, request representations,
session IDs and submitted account names are never forwarded. The controller remains
the transport identity; source attribution grants no authorization.

Native diagnostics in Console shows pending count, oldest pending event, last
confirmed delivery and sanitized failure codes. It warns after 83 days of backlog
and retains a possible-loss warning after an observed interruption exceeds 90 days.
Windows channel retention remains the Windows administrator's responsibility.

Every setup reconciles settings and creates a disabled, temporary Keycloak client
to verify an actual administrator event reached Windows. It deletes that client
afterward; the saved probe UUID permits cleanup after interrupted setup. The probe
is prioritized over old backlog. Setup fails if source schema, policy or delivery
cannot be confirmed. It does not clear history or pairing. Initial events before
audit enablement cannot be recovered. Reopen Event Viewer if it caches old messages.

Setup runs this check through `rokorag-secret-entrypoint`: `docker exec` does not
inherit credentials expanded by the container's main process. Failures identify
configuration, authentication, policy, history, probe, delivery or cleanup without
printing credentials or raw server responses. A failed check still blocks setup.

Validation: run `ROKORAG_TEST_KEYCLOAK_AUDIT=1` with the existing pytest suite to
exercise isolated Keycloak/PostgreSQL containers; `ROKORAG_ENVOY_DOCKER_COMMAND`
can select the local Docker command. Installed Windows channel rendering and
service-account confirmation remain a separate acceptance step.
Set `ROKORAG_TEST_CONSOLE_IMAGE` to a built Console adapter image to additionally
exercise the actual deployment command with credentials only in `/run/secrets`,
including repeat verification and a failing invocation without the launcher.

### Secret handling review (2026-11-13)

The current stack uses Swarm secrets. The launcher reads their mounted files and
exports values only to its child process, rather than embedding values in service
specifications. PostgreSQL and oauth2-proxy already consume secret files directly.
The audit worker receives the shared database credential, not the Keycloak
administrator password; Console uses both for setup verification.

| Credential | Current consumers |
| --- | --- |
| PostgreSQL password | PostgreSQL, Keycloak, Console, application, indexing/scan/model/configuration/audit workers, tunnel manager, LiteLLM and migrations |
| Same password used for RabbitMQ | RabbitMQ, application, indexing and scan workers |
| Keycloak bootstrap administrator password | Keycloak and Console |
| OIDC client/cookie secrets | Console, oauth2-proxy and signoz-authz according to their roles |
| LiteLLM master key | Console, application, indexing/scan workers and LiteLLM |
| SigNoz tokenizer/root credentials | SigNoz |

Recommended follow-up, separate from this verification fix:

1. Replace ongoing bootstrap administrator password grants with a dedicated
   confidential service account. Determine the minimum roles needed for existing
   identity setup/reconciliation and audit policy/probe operations across both
   realms before removing bootstrap access; retain an explicit recovery path.
2. Give RabbitMQ its own password, Keycloak its own database role, and the audit
   worker a role restricted to reading source history and maintaining its delivery
   receipts/status. Separate migration privileges from runtime privileges. Rotate
   credentials through a coordinated update so existing volumes remain usable.
3. Read mounted files directly in application code where supported and avoid
   inherited credential environment variables. Restrict mounts to consumers and
   their service users. This reduces accidental exposure; it cannot protect a
   secret from a compromised process that is authorized to consume it.

[Docker documents](https://docs.docker.com/engine/swarm/secrets/) encrypted Swarm
storage/transport and in-memory mounts for Linux containers. Docker administrators
can still execute commands in recipient containers and read those files. Host
root and Docker administration remain trusted. Swarm autolock protects manager
keys across restarts but introduces a manual unlock/recovery requirement
([Docker autolock documentation](https://docs.docker.com/engine/swarm/swarm_manager_locking/));
it does not prevent access by an administrator of an unlocked running system.
Changing the secret store alone would not remove these trust boundaries.

## Plain-English descriptions

New events explain the operation in a complete sentence, followed by its purpose, requester and affected-object references. Request events do not imply completion; incomplete operations do not imply rollback. Known commands and key purposes have specific explanations. Docker-reported outcomes are explicitly attributed to the application rather than independently verified by Native.

This is a formatter-only change using the existing version 2 Description field. It requires no registration reset. Existing events retain their original stored descriptions.
