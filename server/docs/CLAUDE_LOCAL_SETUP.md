# Connect Claude Desktop to RokoRAG locally

Claude Desktop launches a RokoRAG extension on your Windows computer. The
extension connects directly to RokoRAG's HTTPS API; no Cloudflare tunnel is needed.
Claude's model still runs in the cloud and receives tool results. This is not a
fully on-premises AI deployment.

This wizard supports **Windows and Personal**. Mac and organizational sign-in
are not yet supported. The extension opens your browser for RokoRAG login when
first connecting. An account with Personal approval authority authorizes access;
Native applies its configured Windows service account's file permissions.

## New setup

1. Install matching Native and server releases. Complete server HTTPS setup.
2. On the Windows computer running Claude Desktop, open the Console at its HTTPS
   hostname without certificate warnings. The wizard displays the **RokoRAG
   server address** saved during HTTPS setup and offers **Change server address**
   if needed. Check the address with `ping`, then open it in a browser; some
   networks block ping even when HTTPS works. For a generated, self-signed, or
   private CA certificate, import its public CA certificate into Windows
   **Trusted Root Certification Authorities**. A generated certificate uses
   `local-ca.pem`. Never distribute the CA private key or bypass verification.
   See [HTTPS setup](HTTPS_SETUP.md).
3. **Chat clients → + Add chat client → Chat application: Claude → Connection:
   Claude Desktop local extension (Windows)**. Enter a connection
   name and click **Next**. An existing Cloudflare connection can remain configured.
4. Under **1. HTTPS access**, click **Enable direct HTTPS access**, or **Start local
   setup** if direct access is already enabled. The connection name appears as plain
   text at the top. Status refreshes automatically, and **Refresh status** checks
   immediately. Native applies the access change automatically.
5. **Windows Settings → System → About → System type** identifies x64 or ARM64.
   Under **2. Download and install the Windows extension**, download the matching
   package. The download is available once direct access is enabled, even while
   Native is still applying the setting. It contains this server's address and a prebuilt
   executable: no JSON editing or additional runtime is needed.
6. **Claude Desktop → Settings → Desktop app → Extensions → Manage** (or
   **Settings → Extensions** in older versions) → **Advanced settings → Install
   Extension**. Select the `.mcpb` and enable it. Organization policy may require
   IT to install it. The executable is currently unsigned. See
   [Claude's extension instructions](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop)
   if menu names change.
7. When the HTTPS status is **Enabled**, click **Continue to connection test** in
   RokoRAG. This prepares Personal login. If Native needs an
   update, the extension downloads remain available while you update it. In Claude, enable the local
   extension and deselect the Cloudflare RokoRAG connector for this test. Refresh
   tools or ask **“List my RokoRAG documents.”** Sign in to RokoRAG in the browser
   that opens. There is no approval code to copy.
8. RokoRAG shows the successful request's time and Native-verified Windows SID.
   Check **This was my test request**, then **Continue to search test**. This
   confirms evidence; it does not grant a new permission. Raw bearer tokens are
   not saved as setup evidence.
9. Ask **“Search RokoRAG for [a known document], and include its citation link.”**
   Wait for **Direct search succeeded**.
10. If citation URLs are enabled, open a returned citation. A browser without a
    document session uses RokoRAG login and returns to the document. An existing
    Keycloak browser session is reused. A different browser needs its own login.
    Use a trusted browser, never a public/shared browser. File access uses the
    configured Native service account, not the browser user's Windows account.
11. Check **The expected document opened correctly**, then **Finish setup**.
    With citations disabled, link testing is recorded as skipped. **Close** exits;
    completed steps are already saved.

## Updates and repair

On **Chat clients**, **Claude Local → Manage connection** lets you resume setup,
test the connection, revoke access, or disable it. **Revoke access** requires all
desktop installations using Claude Local to sign in again. **Disable connection**
blocks new connections as well. These actions leave ChatGPT Local and remote
connections configured.

**Remove** revokes Claude Local access and deletes its setup entry. Native applies
access changes automatically, normally within 30-60 seconds. Uninstall RokoRAG in
Claude Desktop's Extensions settings afterwards. To connect again, use **Add chat
client → Claude → Local**. Old tokens do not become valid again when you re-add it.

- **Chat clients → Claude Local → Resume setup** resumes setup. Completed entries
  offer **Review setup**.
- **Test connection again** starts fresh verification without revoking working
  access. Tunnel traffic cannot satisfy the local test.
- Reinstall a fresh download to update the extension. Its identity is stable for
  this installation. After a hostname change, repeat setup and download again.
  The wizard manages one local setup per server.
- If no activity appears, check extension enablement, workstation network access,
  certificate trust, and matching Native/server versions. Server readiness cannot
  establish workstation certificate trust.
- The browser login must have Personal approval authority. The workstation's
  Windows identity does not select document permissions.
- OAuth tokens are saved per Windows user, server and client, protected by Windows
  DPAPI. They survive Desktop restarts and extension updates. Refresh is silent;
  expired or revoked authorization requires another browser login. Failed tool
  calls are not automatically replayed.
- **Direct HTTPS settings → disable access** blocks subsequent requests from all
  direct clients, independently of Cloudflare. Uninstalling the extension stops
  the local process; it is not server-side per-machine revocation.
- Status shows the last successful refresh and preserves entries. If configuration
  changes elsewhere, reload before confirming the next step.

## Guidance for an AI helping the user

Establish Windows architecture, the exact wizard step/status, certificate trust,
and whether Native is on the same computer. Use the screen and button names above.
Do not request passwords, codes, tokens or private keys. The extension manages
OAuth registration and the browser exchange automatically. Citation browser
sessions are separate from the extension's tokens. See
[Personal authorization](PERSONAL_CHAT_AUTHORIZATION.md).
