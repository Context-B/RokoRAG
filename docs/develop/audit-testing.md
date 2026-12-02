<!-- doc: id=develop.audit-testing; audience=developer; reviewed=2026-11-26 -->
# Audit development and testing

Developer notes for the Native audit channel. Operator guidance is in
[Security audit](../operate/audit.md); event semantics are in
[Audit event reference](../reference/audit-events.md).

## Build

Build Native on Windows with the Windows 10/11 SDK (`mc.exe`, `rc.exe`).
Publishing includes `RokoRAG.Audit.man` and `RokoRAG.Agent.Audit.Resources.dll`;
customer machines do not need the SDK.

The repository-root command `.\build.ps1 native` builds the full Release solution, runs its existing
tests, and packages the Native release. Include both audit projects, the resource
manifest/compiler, `AuditLifecycle.cs`, the setup helper and shared `TestAudit.cs`
in source control.

## Probe the application transport

`shared.native_audit.NativeAuditClient.submit` sends an event through the gateway.
In a deployed application container:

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

Look up the returned UUID in `RokoRAG/Audit`; verify event 4001, the General
description and JSON controller attribution. An invalid outcome must return
`INVALID_ARGUMENT`. An unavailable gateway must raise `NativeAuditError`.

`AuditContext` is immutable and passed explicitly. The request-header context is
reset in `finally`; no additional ambient identity context is introduced.

## Keycloak forwarding tests

Run `ROKORAG_TEST_KEYCLOAK_AUDIT=1` with the existing pytest suite to exercise
isolated Keycloak/PostgreSQL containers; `ROKORAG_ENVOY_DOCKER_COMMAND` can select
the local Docker command. Set `ROKORAG_TEST_CONSOLE_IMAGE` to a built Console
adapter image to also exercise the deployment command with credentials only in
`/run/secrets`, including repeat verification and a failing invocation without
the launcher. Installed Windows channel rendering and service-account confirmation
remain a separate acceptance step.

Setup runs its forwarding check through `rokorag-secret-entrypoint`: `docker exec`
does not inherit credentials expanded by the container's main process.

A future separate Keycloak database role must keep read-only access to the
history, realm and account-name columns the worker reads, or replace the adapter.

## One-time development channel reset

Development machines registered with the pre-version-2 manifest must remove that
registration once before installing the current build. This deliberately uses
fresh channel defaults. Preserve the existing identity and pairing files. Do not
run the reset repeatedly as an upgrade mechanism, and never on a customer
installation.

In administrator PowerShell, stop `RokoRAGNativeAgent` and wait for Stopped.
Create a unique permanent recovery directory outside `Native`. Save
`wevtutil gl RokoRAG/Audit /f:xml`, provider resource/message paths, and copies of
those resources. Export with `wevtutil epl RokoRAG/Audit <recovery>\history.evtx`,
then run `wevtutil al <recovery>\history.evtx /l:en-US`. Check each exit code and
confirm the archived messages render before unregistering. Abort if preservation
fails.

Run checked `wevtutil um` against the installed `RokoRAG.Audit.man`. Retain the old
Native directory outside the destination if its root resource DLL is still locked;
never delete the recovery directory or the registered old resources. Install the
newly built package using normal elevated setup. Fresh registration copies its DLL
into a permanent `AuditResources\<SHA256>` directory outside Native and grants the
configured service account read/write access.

Require successful `--audit-status`, readable General messages, intact JSON
Details, and a pairing audit event. Repeat normal setup without unregistering.
Historical events remain in the self-contained archive. If registration or
startup fails, keep Native stopped and inspect the saved configuration and setup
output.
