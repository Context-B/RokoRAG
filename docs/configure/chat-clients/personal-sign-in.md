# Personal connector and browser sign-in

Personal mode uses Keycloak to check whether someone may grant access. All granted
connections use the configured Native Windows service account's file permissions.
The approving person may authorize another person's Claude or ChatGPT connection.
RokoRAG does not match their chat account to a Windows account.

## Connect Claude or ChatGPT

1. In **RokoRAG Console → Chat clients**, open the client's setup and verify its address.
2. Update the Cloudflare Published Application path filter using the expression
   shown by the current wizard. It includes `/personal/` callbacks and the narrow
   `/identity/` login routes, in addition to MCP and document routes. Do not put
   Cloudflare Access in front of these paths.
3. Continue to the connection step. The wizard checks Keycloak through this
   connection's address and shows the **RokoRAG sign-in address**. If a check fails,
   select **Check sign-in** after correcting the reported problem. This does not
   move the Console address, change other connections, or restart services.
4. Add or reconnect RokoRAG in Claude or ChatGPT using the wizard's `/mcp` URL and
   automatic OAuth registration.
5. Sign in to Keycloak with an authorized Personal account. Authorization completes
   and returns to the chat client automatically. No approval code or separate
   Console approval is required.
6. Search for a known document and open its citation to verify the connection.

The initial Personal administrator group receives the
`rokorag-personal-approver` role when Personal login is provisioned. Further role
assignments are managed in Keycloak. Removing that role is not silently undone by
later logins. The role allows granting service-account document access; it does
not select a different file identity.

The Personal sign-in clients in Keycloak are provisioned by the deployment host,
not by Console. After changing a connection's address in Console, rerun server
setup on the host before that connection can sign in again; Console reports this
instead of silently using a stale callback address. See
[administrator sign-in](../administrator-sign-in.md).

New connector authorization requires fresh authentication. Queries and refresh-token
exchanges do not. Switching browsers in Claude or ChatGPT does not require
reauthorizing an established connector stored by that provider.

## Open citation links

The document browser has its own session. In the browser used for connector
authorization, Keycloak reuses its existing sign-in without asking for credentials
again. The document opens automatically. A different browser or private window
signs in if it has no valid Keycloak session, then returns to the document.

Document sessions last up to seven days and can be revoked from Console. Browser
logout ends document access without revoking the connector. Citation URLs contain
only document IDs, never access tokens or Windows paths. Sharing a citation does
not share a browser session.

## Local Windows clients

Use the current downloadable Claude extension or ChatGPT plugin. The first request
opens the system browser for the same Personal login. The bridge stores registration
and tokens under the current Windows user's application-data directory, separately
for each server and client, protected with Windows DPAPI. They survive restarts and
extension upgrades. A loopback listener receives only the short-lived OAuth code;
PKCE and exact callback matching protect redemption.

The bridge uses verified HTTPS. Install the server's public CA certificate in the
workstation's trust store when using a private or generated CA. Do not disable TLS
verification. Mac packaging is not included in this change.

## Upgrade and recovery

Deploy the server release to enable connection-specific sign-in. This routing
change does not require a Native update or replacement desktop packages. Existing
Native grants, refresh tokens, pairing, indexed data and Windows identity are retained.
Unfinished browser login transactions are discarded by migration; start those logins
again. An existing browser session may need a new login.

The legacy shared `identity_origin` setting is removed when configuration is loaded
and saved. Console sign-in stays on the server HTTPS address. Each remote connection
uses its own configured tunnel, and local connections continue to use the server
address even if all tunnels are unavailable. The old `https login-origin` command
now explains this change instead of modifying deployment configuration.

If authorization fails, keep the diagnostic reference shown in the browser. Check
Console and MCP service logs for that reference. In Chat clients, open the affected
connection and select **Check sign-in**. Do not change another connector's address.

## Address and token boundaries

The incoming host must match the selected connection's configured address. The
private proxies overwrite Keycloak forwarding headers using that validated address;
client headers cannot choose an arbitrary issuer. Keycloak is not published directly.
Its discovery, login forms and token exchange use the same connection origin, including
the `/identity` prefix. The login transaction binds the OAuth client, issuer and exact
callback; a callback on another connection cannot complete it. ID-token signatures,
issuer, audience, nonce, PKCE, fresh-login and approval-role checks remain required.

These Keycloak ID tokens prove permission to approve. Native separately issues the
MCP access and refresh tokens for local (`direct`), Claude remote and ChatGPT remote
connections. Sharing Keycloak users does not share these MCP grants or their audiences.
Personal file access still uses the Native Windows service account.

The isolated Keycloak integration test covers two HTTPS origins as seen after proxy
TLS termination, login forms, redirects and code exchange. Full acceptance testing
still needs actual Claude/ChatGPT clients, trusted server HTTPS and the Cloudflare
route. Test local access with the tunnel unavailable as well as remote access.
