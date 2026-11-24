# Claude Desktop HTTPS proxy

Standalone Go stdio-to-Streamable-HTTP bridge. Packaged bundles use browser OAuth
by default (`--oauth --client claude`). Personal sign-in grants access using the
configured Native service-account permissions, not the desktop user's Windows
identity. See [authentication](../../docs/configure/chat-clients/windows-mcp-authentication.md).

For installation, use **Chat clients → + Add chat client → Claude → Local MCP
extension (Windows)**. The Console offers x64 and ARM64 packages already configured
for the server. See [the local setup walkthrough](../../docs/configure/chat-clients/claude-local.md).
The commands below are for developers building standalone or diagnostic packages.

From the repository root, with Python 3.10+ and Go 1.26+ installed on the build machine:

```powershell
python clients/claude-desktop/mcp_package.py --url https://rag.example.com/mcp
```

The script uses only Python's standard library and invokes Go internally; no dependencies or preliminary packager build are needed. It works from any working directory when invoked using its path. Output defaults to `dist/` beside the script. Use `--out` to override it; relative output paths resolve against your current working directory. Version defaults to the adjacent `VERSION` file, also used by release builds.

Without `--auth-url`, the packager creates eight browser-OAuth archives: normal and diagnostic variants for Windows amd64/arm64 and macOS amd64/arm64. Choose the archive matching the computer's architecture. Executables require no Go, Python, Node, or .NET installation. Builds are unsigned; signing/notarization and public marketplace submission are outside this prototype.

Windows authentication uses `/oauth/windows` on the same HTTPS origin. Native and the application must both be updated, paired, and have that MCP connection enabled. No extra port, certificate, or setup properties are needed. Tokens stay in memory, renew 30 seconds before their five-minute expiry, and are invalidated after a 401; the failed MCP operation is not replayed. `rokorag-proxy.exe --url https://rag.example.com/mcp --check-auth` checks authentication without starting MCP. macOS has no Windows SSPI implementation and does not acquire credentials. `--windows-auth=false` is available for unauthenticated transport fixtures; authentication failures never cause automatic fallback. The older explicit `--auth-url` option remains compatible with deployments using a separate Native listener.

Run packaging tests from the repository root with `python -m unittest discover -s clients/claude-desktop -p "test_*.py"`. Run proxy tests with `go test ./...` from `clients/claude-desktop/`.

Install the `.mcpb` through Claude Desktop's Extensions settings. The bundle fixes the full deployment endpoint in `--url`; repackaging changes it without changing proxy source. Use the diagnostic variant for the identity investigation. Do not install both variants at once. A controlled HTTPS MCP endpoint can test transport independently of production authentication. System-trusted enterprise certificate authorities are supported; certificate verification cannot be disabled.

## Capture

`--capture off` is the default. `redacted` records event timing and kinds only. `raw` records arguments, startup environment values, OS process identity, incoming MCP messages, outgoing messages, and upstream HTTP headers and bodies. Bytes are JSON base64 strings. SSE is captured line by line. No external telemetry is sent.

Windows authentication exchanges bypass capture entirely. Authentication headers, cookies and proofs are excluded even from raw HTTP diagnostics. Raw application payloads and environment variables can still contain other secrets.

**Raw capture can contain reusable credentials and document contents.** Only enable it for a controlled diagnostic session. Logs default to `RokoRAG/claude-desktop/logs` underneath `os.UserConfigDir()` (Windows: `%AppData%`; macOS: `~/Library/Application Support`). Override with `--log-dir`. Each run creates its own subdirectory. Files use mode 0600 and directories 0700 on Unix; Windows uses its built-in `icacls.exe` to restrict the run directory to the current user's SID, with inheritance disabled. Capture setup fails if permissions cannot be restricted. Each run retains four 25 MiB files, and prior runs remain until you delete them. Delete captures after inspection. Never attach raw captures to a public issue.

Inspect `startup`, `stdin`, and the first tool request for unexpected environment variables, capabilities, identity assertions, and configured credentials. A username or clientInfo field is not proof of identity. stdout is reserved exclusively for JSON-RPC; diagnostics go to stderr and capture files.

## Boundaries

Messages/events are limited to 8 MiB, requests time out after two minutes, and at most 32 requests run concurrently. Initialization is forwarded synchronously to establish negotiated headers. Closing stdin cancels in-flight requests. No requests are retried and redirects are rejected. The proxy supports POST JSON/SSE responses and empty notification acknowledgments; it does not open a persistent GET subscription stream or implement session resumption. This matches the current stateless JSON RokoRAG server. Cancellation notifications are forwarded upstream. Raw capture operates on application payloads, not TLS records.
## Windows identity experiment

Native discovers its Windows service identity and supplies it through the initial
MCP authentication response. `--auth-spn` is no longer a proxy or packaging option.
Version 0.4.0 bundles require the updated Native discovery protocol; update both
together. No additional server configuration is needed.

The separate `cmd/negotiate-probe` diagnostic uses Windows SSPI to test HTTPS
Negotiate authentication with current logon credentials. It is not packaged in
the MCPB or used by the production proxy. Build/run instructions and measured
results are in [the Native identity lab](../../win-native/tests/NegotiateLab/README.md).

Explicit `--auth-url https://native-host/auth/windows/token` selects Windows
enterprise authentication and produces Windows targets only, without `--oauth`.
It is not compatible with Personal mode. Producing a macOS binary does not mean
that macOS deployment or client acceptance has been validated.
