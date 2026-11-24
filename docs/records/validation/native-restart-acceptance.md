# Native Agent restart test - 2026-09-24

Tested the running Windows development Agent process against the local RokoRAG
Swarm deployment. This is not Windows service or host-reboot acceptance.

## Observations

- Before restarting, the Agent reported configuration revision 2 and
  `hydrated=true`. PostgreSQL contained two active roots. The current indexing
  job had completed 293 of 549 tasks with no failures.
- Restarting the Agent with its captured executable, arguments, working
  directory and environment preserved its instance identity. It reported
  revision 0 and `hydrated=false`. During the initial observation, ongoing
  indexing did not restore the roots and the job count remained unchanged.
  This observation alone does not establish why that job was not advancing.
- For an isolated test, indexing and Console replicas were temporarily held
  at zero and the scan worker's main process was suspended. The existing
  Native trust worker remained running. The Agent was restarted again.
- Read-only configuration probes did not call `ensure_hydrated`. Immediately
  after startup and again roughly a minute later, the Agent remained at
  revision 0 with `hydrated=false`.
- Two calls to the production `native_scan_stream.scan_files` function through
  the scan worker's configured Unix socket failed with gRPC `UNAVAILABLE`,
  `Native traversal did not complete`, and zero files. The requests used the
  latest job's saved folder scope, without publishing tasks or reconciling
  deletions.
- After explicitly calling the existing `ensure_hydrated` operation, revision
  2 was restored. The same scan completed successfully with 549 files.
- Desired configuration and pairing-file hashes and the Agent instance ID
  matched before and after. Held replicas were restored and the scan worker
  was resumed.

An earlier probe from the API container lacked the scan worker's socket and
failed to connect; it was discarded and is not evidence for this finding.

## Meaning and limits

FR-045's watched-root recovery gap is reproduced. Database ownership does not
itself restore the Agent's volatile source catalog after restart. Existing
HTTP storage operations and file downloads call `ensure_hydrated`, so those
operations can restore roots as a side effect; the gRPC scan path does not.

The control test demonstrates successful traversal after restoring roots,
not completion of a new end-to-end indexing job. Chat configuration recovery,
gateway trust recovery, Native Windows service restart, host reboot, and
simultaneous restart acceptance remain separate work.

## FR-045 implementation and automated verification - 2026-09-24

Both apps now implement recovery through the existing paired controller channel.
Native retains a boot-specific configuration request until the existing roots,
chat PUT handlers succeed. RokoRAG's configuration worker checks this request every
30 seconds, pushes database roots and deployment chat settings through the
existing shared implementations, and verifies acknowledgement from the same boot.
It also reasserts configuration on its own restart and retries errors with the same fixed 30-second wait. Native never pulls desired configuration. Source identities, revisions and
desired activation remain in the existing database snapshot.

Native scans return an explicit configuration-pending response before hydration.
RokoRAG retries that response and connectivity failures without exhausting the scan
traversal budget. Neither condition supplies successful traversal completion or
permits deletion reconciliation. Console exposes read-only recovery status.

Automated verification: 120 targeted RokoRAG tests and 123 Native tests passed.
Coverage includes authenticated endpoint access, acknowledgements through the
real roots/chat handlers, rejected and duplicate pushes, scan hydration
gating, Native boot changes, RokoRAG worker restart, a restart during reconciliation,
partial failure/retry, recovery health and deployment wiring.

These changes have not been deployed for a new live acceptance run. The earlier
observations above describe the previous implementation. Before release, deploy
both apps and exercise Native-only, RokoRAG-only and simultaneous restarts plus a
network interruption. Verify automatic recovery without Console/file-access side
effects, unchanged pairing/source revisions/activation, chat readiness, successful
scans and repeated idempotent recovery. Windows service and host reboot acceptance
also remain outstanding.
