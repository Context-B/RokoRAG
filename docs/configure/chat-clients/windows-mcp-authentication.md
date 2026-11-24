# Windows MCP authentication

The shipped Go bridge in `../../../clients/claude-desktop` translates desktop stdio MCP to
verified HTTPS. Its release version comes from that directory's `VERSION` file.
Console-generated bundles and developer bundles use browser OAuth by default
(`--oauth --client claude` for Claude). ChatGPT bundles select `--client chatgpt`.

Personal sign-in uses Keycloak and the configured Personal approver role. Native
issues connection-specific MCP grants and applies document permissions using its
configured Windows service account. Signing in does not adopt the desktop user's
Windows identity. Tokens are separate from Native application pairing.

Explicit Windows-auth bundles remain an enterprise integration option. Supplying
`--auth-url` to the developer packager selects that mode and Windows targets only;
it is incompatible with Personal sign-in. `/oauth/windows` rejects Personal mode.
No approval-code workflow is supported.

## Citation links and the separate browser session

A citation URL contains no bearer token. The browser signs in independently through
its document origin and receives a Secure, HttpOnly session cookie. Document access
is checked by Native. Use `/documents/session` to sign out, or **Document link
settings → Manage browser sessions** to revoke browser access.

## Setup and verification

Follow [Direct HTTPS setup](direct-https.md), [Claude local setup](claude-local.md)
and [Personal authorization](personal-sign-in.md). For remote routes,
copy the Path filter from the connection wizard; do not add `/oauth/windows`.

Verify browser callback, search, original-document access, token renewal, restart
and revocation for each client and identity mode. Remote reconnection evidence does
not establish local connector acceptance. Use [installer scenarios](../../develop/acceptance-scenarios.md) for deployment verification.
