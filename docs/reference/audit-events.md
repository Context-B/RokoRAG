<!-- doc: id=reference.audit-events; audience=administrator, security reviewer; applies_to=Windows Native host; reviewed=2026-11-26 -->
# Audit event reference

This page describes the events RokoRAG writes to the Windows `RokoRAG/Audit`
channel and the guarantees around them. For viewing events and repairing
recording, see [Security audit](../operate/audit.md).

## Required recording

Before a sensitive operation, Native writes an attempt and confirms its UUID is observable in the Windows channel. After the operation it confirms an outcome before returning success or secret material. Confirmation polls for up to two seconds per event; an EventWrite API success alone is insufficient. Windows can return success when no event consumer is recording. See [Microsoft's EventWrite contract](https://learn.microsoft.com/en-us/windows/win32/api/evntprov/nf-evntprov-eventwrite).

- **Attempt cannot be recorded:** credential reads/writes, pairing grants/enrollment, and certificate issuance/renewal are refused with `AUDIT_UNAVAILABLE`.
- **Mutation completed but its outcome cannot be confirmed:** return `AUDIT_OUTCOME_UNCONFIRMED`. State may have changed. Inspect state before retrying; do not assume rollback. Secret responses are withheld.
- **Revocation or identity reset:** remains available during an audit outage. Native attempts both records and reports a warning if confirmation fails.
- **Existing valid identity:** audit readiness is distinct from liveness. Ordinary startup and status remain available. Routine certificate renewal is blocked during an outage; an existing unexpired serving certificate can continue serving. An expired/missing identity still requires repair.

An attempt without an outcome can also indicate a process crash. Windows events and application state are not one atomic transaction. Confirmation proves local observation, not remote collector delivery or protection against a privileged administrator clearing the log.

Transport failures rejected before Native receives a request remain Windows/transport diagnostics, not audit events.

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
| 4001 | Event reported by the Docker application, including forwarded Keycloak history |
| 9001–9005 | Native started, stopped, recording recovered, prior recording outage, explicit readiness probe |

Certificate signing success means signing completed; the enclosing enrollment/renewal outcome establishes completion of the grant. A failed mutation does not promise no partial effects. Expected missing-key status is recorded as unavailable; successful status and ordinary health polling are quiet.

No passwords, provider secrets, TDE key bytes, pairing codes, private keys, raw endpoint URLs, request bodies, or arbitrary exception messages are recorded. Target identifiers are validated UUIDs, certificate identifiers, key purposes, or fixed command names. Invalid identifiers use fixed placeholders. Local administration uses the caller's Windows SID.

Repeated anonymous access denials are aggregated in bounded memory over 30-second windows, with count and first/last occurrence. Identified authorization denials and credential/trust operations are not sampled. Pending aggregates can be lost on process exit or a logging outage. An outage produces an immediate sanitized application error; after recording resumes, Native records the prior outage and recovery. It cannot reconstruct missing events or report a clean shutdown after a crash.

## Event format and descriptions

Events use Windows event version 2: `EventUuid`, JSON `Payload`, and `Description`. **General** displays the readable description; **Details** retains the JSON. Existing registrations are preserved rather than migrated. There is no schema-upgrade framework. Reopen Event Viewer after registration changes.

Each description explains the operation in a complete sentence, followed by its purpose, requester and affected-object references. Request events do not imply completion; incomplete operations do not imply rollback. Known commands and key purposes have specific explanations. Docker-reported outcomes are explicitly attributed to the application rather than independently verified by Native. Existing events retain their original stored descriptions.

## Channel registration

First registration supplies defaults of **256 MiB, overwrite oldest events, automatic archives disabled**. The service account receives channel read/write permission for recording and confirmation, without permission to clear the log. Administrators and SYSTEM retain full access; Event Log Readers can read it.

Setup preserves any existing channel/provider registration and does not reapply enablement, ACLs, capacity, rollover, archive, or file-location defaults on upgrade. Native never changes these settings. Policy conflicts or denied registration produce a warning rather than undoing installation. Fresh identity provisioning cannot proceed without confirmed auditing: setup leaves the service installed and asks the administrator to correct audit configuration and rerun setup.

Message resources are registered from an `AuditResources\<SHA256>` directory beside, not inside, the replaceable Native payload, so repeat installation does not replace a loaded DLL. Uninstallation does not unregister or clear the channel.

## Events from the Docker application

The Docker application records events through the `Audit.Submit` operation on the private Native gateway. Each submission carries caller-generated event and operation UUIDs, an action, an outcome, a reason and an optional target. Actions and reasons are code-like strings of 1–64 characters; targets are identifiers of at most 128 characters. Outcomes are `attempt`, `succeeded`, `failed`, `denied`, or `observed`. Credentials, request bodies and free-form user content are never included.

Native supplies the timestamp and verified application identity. Event 4001 carries `origin: docker-application` and `applicationAction` in its JSON. The application forwards the signed-in user's context separately; the paired application remains the transport identity, and forwarded attribution never grants authorization.

A successful response means Windows retained the event UUID. The client uses a five-second deadline with retries disabled. On timeout or failure, recording may already have occurred, so it is not retried automatically. There is no audit queue, event database, deduplication or batching.

For the first full index, updates, full reindexing and job resumption, an
explicit `AUDIT_RECORDING_UNAVAILABLE` response permits the authorized request
to continue. This applies to request attempts, outcomes and the `index.start`
event before job creation, including scheduled starts. Cancellation, completion
and activation already tolerate recording failures. These job events log a
warning with a fixed description, action, outcome, operation UUID, event UUID
and error category. Identity, session, target and exception details are omitted.
The next confirmed event in the same process logs recovery without replaying
earlier events.

This exception does not cover configuration changes that share the
`index.request` code, access checks, credentials, or pairing. Authentication,
authorization, connectivity and protocol errors still block required submissions.

Setup requires an acknowledged audit event through the gateway before loading application images, then checks audit recording from the deployed Console, application and workers before reporting completion. These checks also run on unchanged reinstalls. A failed acknowledgement stops setup without repeating the write. Rejected credentials need pairing repair; denied audit requests need gateway routing and application authorization checked; unavailable Windows recording needs the audit channel and Native service-account permissions checked.

## Who is recorded

Console sessions retain the verified issuer, subject, display name and a random audit session UUID. The audit UUID is not a login credential. Internal administration APIs verify the Console session and CSRF token themselves; they do not accept a caller-supplied username as proof of identity.

Indexing and backup jobs record who started them. Scheduled jobs use a system identity; jobs created before this was recorded report an unavailable initiator. A cancellation records the cancelling administrator, without replacing the original initiator.

Opening a document from a citation records the Windows account whose permissions Native checked, alongside the paired application. In Personal mode, the person approving a chat connection and the Windows account used for file access are different: an approval event identifies the approver; a document event identifies the Windows account. Neither event implies the browser saved or opened the document.

Sensitive application changes require a confirmed attempt record. Outcomes are recorded around the operation itself, before any error page is shown. If a completed change's outcome cannot be confirmed, the response says so and asks the administrator to check the result before retrying. Background completion records are attempted after database commits; failures produce diagnostics and do not replay completed work. A crash between commit and recording can leave an attempt without an outcome.

Backup workers keep the initiator across package creation and delivery. Host restore records identify the effective host user ID, not a web user. Sign-out, revocation, cancellation and restore remain possible during recording outages, with diagnostic reporting.

## Keycloak sign-in history

Setup enables authentication/account security events and administrator events in the `master` and `rokorag` realms. Both histories expire after 90 days. Administrator request representations are disabled; ordinary successful token refreshes are excluded. Existing listeners and unrelated realm policy are preserved. Installations without Native keep local Keycloak history without Windows forwarding.

With Native enabled, `keycloak-audit-worker` reads committed history from the pinned Keycloak PostgreSQL schema and sends it through `Audit.Submit`. It never writes Keycloak tables. This internal schema dependency is isolated in `shared/keycloak_audit.py`; Keycloak upgrades require the live adapter check.

Delivery receipts store source IDs and confirmation time, not copied event payloads. A database lock prevents concurrent forwarding. Receipts are committed only after Native acknowledges both the event UUID and its Keycloak source reference. Install matching Native and Docker packages.

During a Native outage sign-in continues and forwarding backs off, then catches up from retained history. Delivery is **at-least-once**: an interrupted response or restored database can produce duplicates with the same deterministic event UUID. This is the only audit path that retries. Local-history deletion, expiry or database loss cannot be reconstructed.

Windows **General** separates the original occurrence time from Native's recording time. **Details** includes source realm, action, account references and allowed resource identifiers. A displayed account name is its name at forwarding time. Failed sign-ins do not prove the attempted user's identity. Raw detail JSON, request representations, session IDs and submitted account names are never forwarded.

The Console's **Native Agent diagnostics** page shows pending count, oldest pending event, last confirmed delivery and sanitized failure codes. It warns as pending events approach expiry and keeps a possible-loss warning after an interruption longer than 90 days.

Every setup creates a disabled, temporary Keycloak client to verify that an administrator event reaches Windows, then deletes it; a saved probe UUID permits cleanup after an interrupted setup. Setup fails if source schema, policy or delivery cannot be confirmed. It does not clear history or pairing. Events from before audit was enabled cannot be recovered.
