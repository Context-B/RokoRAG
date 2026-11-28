<!-- doc: id=configure.chat-clients.personal-sign-in; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Personal sign-in and document access

This page explains how chat clients and browsers get access in Personal mode
(shown in the Console as **Single Windows user**), how to connect more people, and
how document permissions are checked.

## How Personal sign-in works

- When a chat client connects for the first time, it opens a RokoRAG sign-in page
  (Keycloak). Someone with **Personal approval authority** signs in to approve the
  connection. There is no approval code to copy, and no separate Console step.
- The approver does not have to be the person using the chat client. RokoRAG does
  not match a chat account to a Windows account.
- Every approved connection reads documents with the file permissions of
  **Native's Windows service account**, whoever uses it.
- Each connection gets its own access from Native. Revoking one connection does
  not affect the others, and sharing a RokoRAG account does not share access.

Personal approval authority is the Keycloak role `rokorag-personal-approver`. The
first administrator's group receives it when Personal sign-in is first set up.
Identity administrators can give it to other accounts in **Identity management**
on the Console Dashboard. Removing it from an account is not undone by later
sign-ins.

Connecting a client needs a fresh sign-in. Searches and token refreshes do not.

## Connect more people

In Personal mode everyone you connect can read every document that Native's
service account can read. Connect only people who should have that access.

Each person's connection must be approved by someone with Personal approval
authority. Either an approver signs in when the person's browser opens the
RokoRAG sign-in page, or an Identity administrator gives the person's own account
that role, which also lets them approve other connections.

- **Claude Desktop or ChatGPT Desktop on Windows:** in **Chat clients**, open the
  **Claude Local** or **ChatGPT Local** card's setup, and download the package
  under **Install or update the extension** (or plugin). The package contains this
  server's address. On the person's computer: make sure it reaches the server
  and [trusts its certificate](../../install/https.md#trust-a-generated-certificate-on-a-workstation),
  install the package as in [Claude Desktop](claude-local.md) or
  [ChatGPT Desktop](chatgpt-local.md), then approve the sign-in at first use.
  **Revoke access** on the local connection signs out every installation.
- **Claude or ChatGPT through a Cloudflare tunnel:** give the person the
  connection's MCP URL (the public address followed by `/mcp`). They add it as a
  custom connector in their own Claude or ChatGPT, then approve the sign-in.
- **Citation links:** each browser that opens one signs in separately.

## How document permissions are checked

Native checks every document before RokoRAG returns any excerpt, name, path or
original file. In Personal mode:

- Native opens each candidate file while impersonating the account that approved
  access, which is its configured service account. Windows must allow that
  account to read the file.
- Native also hashes the current file and compares it with the indexed version.
  Changed files are withheld until they are indexed again.
- Only local NTFS sources that use the service account's own access are
  supported. Files over 512 MiB, SMB sources, sources with stored credentials and
  paths outside registered folders are withheld.
- Missing or invalid tokens, revoked connections and unavailable Native services
  deny access; there is no fallback. Deployment rejects
  `MCP_DOCUMENT_AUTHZ_STUB=true`.
- The candidate scan is bounded, so a search can return fewer results when many
  candidates are denied. Hashing adds disk work for each candidate.

RokoRAG holds plaintext chunks, so the Docker application is trusted to enforce
Native's decisions.

## Citation links and browser sessions

A citation link contains only a document ID, never a token or a Windows path.
Opening it needs a browser session of its own. A browser already signed in to
RokoRAG reuses that sign-in and opens the document; another browser or a private
window signs in first, then returns to the document. Sharing a link does not
share anyone's access.

Browser sessions last up to seven days and survive server restarts. To end one,
open the document address followed by `/documents/session` and select
**Sign out**. To end all of them, use **Document link settings → Manage browser
sessions → Revoke all browser access**. Neither disconnects a chat client. See
[citation links](document-links.md) for settings and troubleshooting.

Do not sign in on a public or shared computer or browser profile: anyone using it
could open documents until the session ends.

## Local Windows clients

The Claude extension and ChatGPT plugin translate the desktop app's local MCP
connection into verified HTTPS requests to the server. The first request opens
the system browser for Personal sign-in. Registration and tokens are stored per
Windows user, server and client in the user's application-data folder, protected
with Windows DPAPI; they survive restarts and updates. A loopback listener receives
only the short-lived sign-in code, protected by PKCE and exact callback matching.

The client verifies the server's certificate: install the public CA certificate
on the workstation for a generated or private certificate, and never disable
verification. Mac packages are not available.

Windows-authentication packages are a separate enterprise option and cannot be
used with Personal sign-in; the server rejects `/oauth/windows` in Personal mode.

## Sign-in addresses for each connection

Each connection signs in through its own address. Local connections use the
server's HTTPS address, so they keep working when a tunnel is down. Cloudflare
connections use their tunnel's public address. The sign-in pages, discovery and
token exchange all stay on the connection's own address, and a sign-in started on
one connection cannot complete on another.

The Keycloak clients behind these sign-ins are created by server setup on the
Linux host, not by the Console. **After you change a connection's address in the
Console, run server setup again** (`sudo ./setup.sh`) before that connection can
sign in. The Console reports this rather than using an out-of-date address.

If sign-in fails, keep the diagnostic reference the browser shows and look for it
in the Console and MCP service logs. In **Chat clients**, open the affected
connection and select **Check sign-in**. Do not change another connection's
address to fix it.

## Technical boundaries

The incoming host must match the selected connection's configured address; client
headers cannot choose a different issuer, and Keycloak is not published directly.
The sign-in transaction binds the OAuth client, issuer and exact callback.
ID-token signature, issuer, audience, nonce, PKCE, fresh-sign-in and approval-role
checks all apply.

These Keycloak ID tokens prove permission to approve. Native separately issues the
MCP access and refresh tokens for local, Claude remote and ChatGPT remote
connections. Refresh tokens rotate but have no time-based expiry: revocation is
the way to end access.
