# Pairing initialization and recovery

Use [Native pairing protocol 3](../docs/NATIVE_PAIRING.md) for enrollment, hourly
certificate maintenance, endpoint changes and recovery. On Windows, use
[registration](../../win-native/docs/registration.md) for elevated code creation.

Linux setup accepts the pasteable pairing code. No pairing-token file, SPIRE
recovery journal, role issuance or `refresh-pairing.ps1` command is supported.
The gateway owns the runtime application credential; host maintenance retains
the protected installation identity. Do not delete indexed data to repair pairing.

Validate enrollment replay, revocation, same-key renewal and interrupted maintenance
with `tests/test_native_enrollment_v2.py`, `tests/test_native_maintenance_v2.py`,
`tests/test_native_recovery.py` and the Native trust tests. The `_v2` test filenames
are historical names; the supported protocol is 3.
