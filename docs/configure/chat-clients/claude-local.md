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

Each numbered step is one action. Steps happen in the **Console**, in a browser
on the Windows computer that runs Claude Desktop, and in **Claude Desktop** on
that same computer. The steps are grouped into stages under the headings below,
which match the sections of the Console's local setup wizard. Each stage ends
with a **Checkpoint**: what you see when the whole stage has worked. If you
do not reach it, the "You should see" and "If" lines under each step show where
it went wrong.

### Before you start

- RokoRAG is installed and server HTTPS setup is complete. Native and the server
  must come from the same release; the wizard reports when Native needs an update.
- The Console opens on this computer over HTTPS **without** a certificate
  warning. To check the connection, run `ping` with the server's hostname, then
  open the Console address in a browser; some networks block ping even when
  HTTPS works. For a generated, self-signed or private CA certificate, import its
  public CA certificate into Windows **Trusted Root Certification Authorities**.
  A generated certificate uses `local-ca.pem`. Never distribute the CA private
  key or bypass the warning. See [HTTPS setup](../../install/https.md).
- The Console **Dashboard** shows a **Chat clients** tile. If it does not, your
  account lacks the Pipeline administrator role; ask an Identity administrator
  to grant it.
- The installation uses Personal mode: **Chat clients → Configure chat identity**
  shows **Active identity mode: Single Windows user**. Other modes cannot use
  this connection.
- You know whether Windows is x64 or ARM64: **Settings → System → About →
  System type**.

### Open the local setup wizard

1. **Console:** on the Dashboard, select **Chat clients**.
   - You should see: the **Chat clients** page with a **+ Add chat client** button.
   - If a **Claude Local** card is already listed: do not add another; the
     wizard manages one local setup per server. Select **Resume setup** on that
     card and continue with the step that matches the section it shows.
2. **Console:** select **+ Add chat client**.
   - You should see: **Add a chat client**, with **Chat application**,
     **Connection** and **Connection name** fields.
3. **Console:** set **Chat application** to **Claude**, then set **Connection**
   to **Claude Desktop local extension (Windows)**.
   - You should see: **Connection name** filled in as `Claude - Local Windows`.
     You can change the name.
4. **Console:** select **Next →**.
   - You should see: **Connect Claude Desktop to RokoRAG locally**, showing the
     **RokoRAG server address** and section **1. HTTPS access**.
   - If the page says the wizard supports Windows with Single Windows user
     identity: this installation is not in Personal mode, and this setup cannot
     continue.

**Checkpoint:** the Console shows **Connect Claude Desktop to RokoRAG locally**
with the **RokoRAG server address** and section **1. HTTPS access**.

### 1. HTTPS access

5. **Console:** compare the **RokoRAG server address** with the address in the
   browser's address bar.
   - You should see: the same address, with no warning box below it.
   - If a warning says the saved HTTPS address points to this computer, or that
     the active HTTPS address and Direct MCP settings do not match: stop and fix
     the address as the warning describes. After the server address changes,
     server setup must be rerun on the Linux host before sign-in works through
     the new address; see [Administrator sign-in](../administrator-sign-in.md).
6. **Console:** select **Enable direct HTTPS access**. If that button is not
   shown and **Start local setup** is, select **Start local setup** instead:
   direct access is already enabled.
   - You should see: the status line change to **Applying changes**, then to
     **Enabled**. Native normally applies the change within 30–60 seconds. The
     status refreshes by itself; **Refresh status** checks immediately. You can
     carry on with steps 7–9 while it shows **Applying changes**.
   - If the status shows **Unable to confirm access**: Native is not reporting.
     Check that Native is running and reachable, and that Native and the server
     come from the same release.

**Checkpoint:** the **RokoRAG server address** matches the browser's address bar
with no warning box, and the status shows **Enabled**. While it still shows
**Applying changes**, you can start the next stage.

### 2. Download and install the Windows extension

7. **Console:** select **Download Windows x64 extension** or **Download Windows
   ARM64 extension**, matching this computer's Windows type.
   - You should see: a `.mcpb` file downloaded. It contains this server's address
     and a prebuilt executable; no JSON editing or additional runtime is needed.
8. In Claude Desktop, click your name at the bottom left and open **Settings**.
   Select **Desktop app** in the sidebar, scroll to the bottom, and click
   **Manage** in the **Extensions** row. From File Explorer, drag the downloaded
   `.mcpb` file onto **“Drag .MCPB or .DXT files here to install”** in the upper
   **Extensions** section, above **Local MCP servers**. Confirm the installation.
   - You should see: RokoRAG in Claude Desktop's list of extensions.
   - If organization policy blocks installation, give the package to IT. The
     executable is currently unsigned. Do not install the diagnostic variant
     alongside this extension. If the menu names differ, see
     [Claude's extension instructions](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop).
9. **Claude Desktop:** enable the RokoRAG extension.
   - You should see: the extension shown as enabled.
10. **Console:** when the status shows **Enabled**, select **Continue to
    connection test**.
    - You should see: section **3. Verify the local connection**, with "Waiting
      for a successful authenticated request."
    - If the button is unavailable: the status is not yet **Enabled**; wait, or
      follow step 6's guidance. If Native needs an update, the extension
      downloads remain available while you update it.

**Checkpoint:** Claude Desktop shows the RokoRAG extension as enabled, and the
Console shows section **3. Verify the local connection** with "Waiting for a
successful authenticated request."

### 3. Verify the local connection

11. **Claude Desktop:** if Claude also has the Cloudflare RokoRAG connector,
    deselect it for this test, so the request uses the local extension.
12. **Claude Desktop:** ask **"List my RokoRAG documents."** (or refresh the
    extension's tools).
    - You should see: your browser open the RokoRAG sign-in page.
13. **Browser:** sign in with an account that has Personal approval authority.
    There is no approval code to copy.
    - You should see: Claude list documents, and the Console show "Windows
      identity verified" with the time of a successful local request. The
      identity is Native's Windows service account, not the browser user's
      account. Raw bearer tokens are not saved as setup evidence.
    - If the Console keeps waiting: sign in when prompted, check certificate trust
      on this computer, check the extension is enabled, and check Native and the
      server come from the same release.
14. **Console:** check **This was my test request** if the time matches your
    request, then select **Continue to search test**. This confirms evidence; it
    does not grant a new permission.
    - You should see: section **4. Test search and document links**.
    - If the request was not yours: select **Discard this request and test
      again** and repeat step 12.

**Checkpoint:** the Console shows section **4. Test search and document links**.

### 4. Test search and document links

15. **Claude Desktop:** ask **"Search RokoRAG for [a document you know], and
    include its citation link."**
    - You should see: the Console show "Direct search succeeded."
16. **Claude Desktop, then the browser:** open the citation link in Claude's
    answer. A browser without a document session uses RokoRAG sign-in and then
    returns to the document; an existing sign-in in that browser is reused, and a
    different browser needs its own sign-in. Use a trusted browser, never a
    public or shared one.
    - You should see: the document open, and the Console show "Document
      delivered. Confirm it opened correctly."
    - If the Console says citation URLs are disabled: document-link testing is
      recorded as skipped. Go to step 18.
17. **Console:** check **The expected document opened correctly**.
18. **Console:** select **Finish setup**.
    - You should see: "Setup complete. Your settings and test results are saved."
      **Close** exits; completed steps are already saved.

**Checkpoint:** the Console shows "Setup complete. Your settings and test results
are saved."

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

The extension manages OAuth registration and the browser exchange automatically.
Citation browser sessions are separate from the extension's tokens; see
[Personal authorization](personal-sign-in.md).
