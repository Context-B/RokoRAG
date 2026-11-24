# Windows identity feasibility lab

This lab tests whether the Go program bundled with Claude Desktop can use the
current Windows logon credentials to authenticate to a RokoRAG Windows receiver
over HTTPS. It uses SSPI Negotiate, which lets Windows choose Kerberos or NTLM.
It does not export a Windows access token or trust a client-supplied username.
The diagnostic receiver is separate from Native and from the production MCP server.

## Build and run on Windows

From the repository root (Go and .NET 10 SDK required only on the build machine):

```powershell
./win-native/tests/NegotiateLab/prepare.ps1
$lab = "$PWD/win-native/tests/NegotiateLab"
$certs = "$PWD/server/.local/dev-certificates"
& "$lab/artifacts/receiver/NegotiateLab.exe" `
  --certificate "$certs/negotiate-lab.pem" `
  --key "$certs/negotiate-lab-key.pem" `
  --fixtures "$lab/artifacts/fixtures"
```

In a second terminal:

```powershell
./win-native/tests/NegotiateLab/test.ps1
```

The receiver defaults to loopback port 17443. Stop it with Ctrl+C. The published
receiver folder is self-contained; the probe is a standalone Go executable.
Neither client requires Python or an installed .NET runtime. The localhost lab
certificate generated during development is in the ignored certificate directory;
it expires in one year and uses the existing development CA. Other machines need
their own matching server certificate and must trust its CA. Never disable TLS
validation or distribute the CA private key.

Each test opens fresh TLS connections, authenticates, and makes three requests
on each authenticated connection. It runs sequentially, with four concurrent
connections, then reconnects. A mismatch in SID, backend connection, or either
fixture decision fails the probe. Standard output contains identity/ACL JSON;
standard error contains failures. Authentication blobs and passwords are never
logged. Identity output itself is sensitive diagnostic data.

`prepare.ps1 -FixtureSid S-1-...` prepares allow/deny fixtures for a specified
**receiver-side** account. The deny rule denies file data reads but leaves security
descriptor reads available to Native's authorization checker. Use a disposable
fixture directory only. The receiver permits only these two fixed filenames.

## Two-machine workgroup matrix

Use disposable test machines/accounts; scripts do not create accounts, modify
passwords, firewall rules, or Windows authentication policies. On the receiver,
run with `--bind <receiver-IP>` and a certificate with that IP/DNS SAN. Allow only
the test client to reach 17443. Run the receiver under the intended service
identity as a separate test; same-user development results do not prove service
account behavior.

On the client, sign in as the test user and run:

```powershell
./test.ps1 -Url https://receiver.example:17443/identity -ExpectedSid S-1-5-21-RECEIVER-USER
```

Get the expected SID from the receiver's local account database, independently
of the probe response. Local accounts on separate machines have different SIDs,
even when their names/passwords match. Do not use the client's SID as the expected
receiver SID. Do not treat a matched account name as a shared enterprise identity.

| Scenario | Required observation |
|---|---|
| Matching local username/password | Record whether Windows accepts; if so, exact receiver SID and ACL results |
| Same username, different password | Authentication rejection, no identity response |
| No corresponding receiver account | Authentication rejection, no guest substitution |
| NTLM disabled by test-machine policy | Rejection unless Kerberos is actually available |
| Domain account, registered HTTP SPN | Record Kerberos, correct domain SID, and ACL results |
| Different receiver process/service account | Repeat all applicable cases |

Use `-ExpectFailure` for negative scenarios, but inspect the error and receiver
log: an unreachable receiver or certificate error is **not** proof that account
authentication was rejected. Restore test policies outside this script.

For domain tests use a DNS hostname and the correct HTTP service principal;
`-Spn HTTP/hostname` can override the default. Do not register SPNs automatically.

## Gateway test

`gateway.compose.yaml` and `gateway.yml` reproduce the deployed Traefik version's
HTTPS HTTP-forwarding behavior on an isolated port. This is a focused hop test,
not a reproduction of the entire production MCP/application/Envoy chain.
Copy the two files to a disposable Docker host. Supply a lab server leaf/key and
CA in a `certs` directory and edit the backend URL/serverName in `gateway.yml`
to match the Windows receiver. The receiver must be reachable from that host.
The gateway leaf must match the hostname used by the client.

```sh
docker compose -f gateway.compose.yaml up -d
# Run test.ps1 -Url https://gateway.example:18443/identity -ExpectedSid ... on Windows.
docker compose -f gateway.compose.yaml down
```

Repeat with **two different Windows users simultaneously**, each expecting its
own SID and fixtures. Also leave one client's connection open while the other
reconnects. Compare backend connection IDs across both outputs. Shared backend
connections, a missing fresh challenge, wrong SID, or changed identity are failures.
The probe rejects an initial 200 response: that can indicate reuse of an already
authenticated backend connection. Ordinary HTTP pooling must not be assumed safe
for connection-bound Windows authentication. Do not resolve failures by trusting
forwarded identity headers or disabling authentication.

Before production work, repeat through an isolated copy of **every actual hop**,
including application forwarding and Native gateways, with intended runtime
accounts. This lab does not implement that production path or channel binding;
TLS termination, relay resistance, account mapping, and Native's SID/group handling
remain production design requirements.

See [RESULTS.md](../../../docs/records/validation/negotiate-lab.md) for measured results and untested environments.

## Production token protocol integration test

The original `/identity` diagnostic above remains available. To exercise the
production Native token endpoint instead, stop that receiver and run:

```powershell
./win-native/tests/NegotiateLab/prepare.ps1
$lab = "$PWD/win-native/tests/NegotiateLab"
$certs = "$PWD/server/.local/dev-certificates"
& "$lab/artifacts/receiver/NegotiateLab.exe" --mode token `
  --certificate "$certs/negotiate-lab.pem" --key "$certs/negotiate-lab-key.pem" `
  --fixtures "$lab/artifacts/fixtures"
```

Then from `clients/claude-desktop` in another terminal:

```powershell
$env:ROKORAG_WINDOWS_AUTH_LAB = '1'
go test ./internal/windowsauth -run TestNativeTokenIntegration -v
Remove-Item Env:ROKORAG_WINDOWS_AUTH_LAB
```

This runs the real Go authentication code against Native's production endpoint
on 17443. A fixture-only HTTPS resource on 17444 validates the issued token and
calls the production token-based ACL service. The test checks both allow/deny
files, a wrong resource, missing/incorrect channel bindings, and concurrency.
It never prints a token. This is not the installed Windows service or full Python
MCP stack. Stop the lab with Ctrl+C after testing.
