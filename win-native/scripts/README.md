# Developer scripts

Run `./scripts/build.ps1`, `./scripts/test.ps1`, and `./scripts/run.ps1` from this
repository. Build and test are developer operations; customers install the compiled
Native executable from the coordinated release bundle.

Native DLLs keep CLR assembly version `2.0.0.0` across compatible builds.
Build and test scripts stamp one UTC instant across the project graph. The
Windows file version encodes year, month/day, hour/minute and second/millisecond
as four numeric components. The informational version carries the semantic
release, build timestamp and Git commit. Coordinated working-tree builds also
include the Native source snapshot hash to identify uncommitted inputs. The
deployment compatibility check uses the release portion before `+`.

For a development instance, provision its machine keys **once from elevated
PowerShell**, before running it under the intended account:

```powershell
$runtimeSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
.\scripts\run.ps1 -agentarguments @('--initialize-identity', '--runtime-sid', $runtimeSid)
```

Use that same data directory when running the app. Release setup performs this
step automatically for its selected service account. The directory defaults to
`C:\ProgramData\RokoRAG\WinAgent`; preserve it and its machine CNG keys across builds.
A non-elevated service opens existing keys; it does not create new machine keys.

If an older failed first start left only `native-trust-v2.json.lock`, provisioning
asks you to type `INITIALIZE NEW IDENTITY`. Confirm only for a failed first
initialization; if this instance previously had pairings, restore its state instead.
Do not delete the identity directory or keys. New attempts record progress before
creating keys and resume with the same instance and keys after an interruption.
After successful provisioning, run `.\scripts\run.ps1` from an ordinary shell.
When already in `scripts`, use `.\run.ps1` instead.

From an elevated session while Native is running:

- `./scripts/create-pairing-code.ps1 -agentendpoint https://windows-host:7446`
- `./scripts/create-pairing-code.ps1 -agentendpoint https://windows-host:7446 -replacecontroller <id>`
- `./scripts/deregister-application.ps1 -nativeapp <installed-executable>`

The installed executable also supports `--trust-status`, `--revoke-controller <id>`,
`--revoke-certificate <issuer-pin> <serial>` and `--retire-issuer <issuer-pin>`.
These operations use the local administrator pipe. Linux uses HTTPS and never
needs access to that pipe. See [registration](../../docs/reference/native-protocol/enrollment.md).

The former `create-pairing-token.ps1` and `refresh-pairing.ps1` file workflows are
removed. No SPIRE bootstrap or public-certificate export is needed for pairing.

The Software KSP provisioning test requires an elevated Windows test shell and is
explicitly skipped otherwise. Ordinary unit tests use isolated test keys. No test
should modify a running installation's identity or service registration.
