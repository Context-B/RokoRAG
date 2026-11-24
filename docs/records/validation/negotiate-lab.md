# Identity lab results - 2026-10-29

Machine and account names below are anonymized. Environment: examplehost, WORKGROUP, not domain joined. Client and receiver ran as
the same logged-in local account. HTTPS used a localhost leaf signed by the
existing development CA, validated through Windows trust; no verification bypass.

| Test | Result |
|---|---|
| .NET receiver build/publish, win-x64 self-contained | PASS, zero build warnings/errors |
| Go build and existing `go test ./...` | PASS |
| Current-user SSPI credentials, no password input | PASS |
| Receiver authenticated account | `examplehost\testuser` |
| Negotiated package / token level | NTLM / Impersonation |
| Exact expected local SID | PASS |
| Allow fixture: Native Authz / impersonated read | Allow / Allow |
| Deny fixture: Native Authz / impersonated read | Deny / Deny |
| Three requests per retained connection | PASS, stable receiver connection ID |
| Four parallel connections, same user | PASS, separate connection IDs |
| Fresh connection after concurrent test | PASS |
| Total successful identity/ACL responses | 18 |
| Intentionally wrong expected SID | PASS: probe rejected identity |
| Unauthenticated request | PASS: HTTP 401, Negotiate challenge |
| Malformed base64 authentication token | PASS: HTTP 400 |
| Different client users concurrently | NOT TESTED |
| Receiver under Native's actual service account | NOT TESTED |
| Separate workgroup machines: matched/mismatched/missing accounts | NOT TESTED |
| NTLM-disabled environment | NOT TESTED |
| Domain Kerberos | NOT TESTED |
| Isolated Traefik hop / full production gateway chain | NOT TESTED |

Initial receiver TLS failed because Windows Schannel did not accept the ephemeral
PEM private key. Importing through an in-memory PKCS#12 into a temporary provider
key container resolved it. No certificate store or machine policy was changed.
The test receiver was stopped after verification.

Conclusion: current Windows credentials can provide a remotely verified identity
and usable impersonation token in the tested same-machine workgroup configuration.
The two tested Native SID decisions agree with actual token access. This does
not establish arbitrary group ACL equivalence, cross-machine identity mapping,
service-account behavior, relay protection, or gateway connection isolation.
Production MCP authentication remains unchanged pending those experiments.

## Production token implementation follow-up

The subsequent Windows token implementation is now available, disabled unless
configured. The token-mode harness exercised production endpoint code locally:

| Test | Result |
|---|---|
| Go SSPI → Native HTTPS → bearer → token-based ACL fixture | PASS |
| Native session allow/deny from retained token | PASS |
| Wrong MCP resource | Rejected |
| Incorrect/missing binding during handshake alone | Windows local NTLM accepted it |
| Incorrect/missing binding with required final SSPI proof | Rejected |
| Four concurrent complete token exchanges | PASS |
| Native regression suite | 174 passed, 1 existing platform/permission skip |
| Targeted Python configuration/Claude/direct tests | 53 passed, 1 skipped |
| Packager tests | 4 passed |
| Additional search/list/retrieval/source/configuration regression run | 60 passed |

The final proof signs the actual TLS binding, exact MCP resource, and per-connection
nonce using the established SSPI context. Tokens are not issued before verification.
Earlier local handshake results alone must not be read as proof of channel binding.
Remote environments and the installed service/full application path remain pending.
