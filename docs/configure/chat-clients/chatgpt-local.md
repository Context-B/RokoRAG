<!-- doc: id=configure.chat-clients.chatgpt-local; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Connect ChatGPT Desktop to RokoRAG locally

ChatGPT Desktop runs a RokoRAG plugin on your Windows computer. The plugin
connects straight to the RokoRAG server's HTTPS address: no Cloudflare tunnel and
no remote connector setup. ChatGPT's model still runs in the cloud and receives
search results. The plugin works in ChatGPT Desktop's local Work threads, not in
ChatGPT on the web.

This setup supports **Windows with Personal mode**. Mac and organizational
sign-in are not supported. An account with Personal approval authority approves
access; Native applies its Windows service account's file permissions.

## New setup

Each numbered step is one action. Steps happen in the **Console**, in a browser
on the Windows computer that runs ChatGPT Desktop, and in **ChatGPT Desktop** on
that computer. The stages match the sections of the Console's local setup
wizard, and each ends with a **Checkpoint**.

### Before you start

- RokoRAG is installed, and the Console opens on this computer over HTTPS
  **without** a certificate warning. If you see a warning, first
  [trust the server's certificate](../../install/https.md#trust-a-generated-certificate-on-a-workstation).
- The Console **Dashboard** shows a **Chat clients** tile. If not, your account
  needs the Pipeline administrator role.
- The installation uses Personal mode: **Chat clients → Configure chat identity**
  shows **Active identity mode: Single Windows user**.
- You know whether Windows is x64 or ARM64: **Settings → System → About →
  System type**.
- **Chat clients** does not already list a **ChatGPT Local** connection. If it
  does, select **Resume setup** on it instead.

### Open the local setup wizard

1. **Console:** on the Dashboard, select **Chat clients**, then
   **+ Add chat client**.
2. **Console:** set **Chat application** to **ChatGPT** and **Connection** to
   **ChatGPT Desktop local plugin (Windows)**.
   - You should see: **Connection name** filled in as `ChatGPT - Local Windows`.
3. **Console:** select **Next →**.

**Checkpoint:** the Console shows **Connect ChatGPT Desktop to RokoRAG locally**
with the **RokoRAG server address** and section **1. HTTPS access**.

### 1. HTTPS access

4. **Console:** check that the **RokoRAG server address** matches the address in
   the browser's address bar, with no warning box below it.
   - If a warning says the address points to this computer, or that HTTPS and
     Direct MCP settings do not match: fix the address as it describes.
5. **Console:** select **Enable direct HTTPS access** (or **Start local setup** if
   direct access is already enabled).
   - You should see: the status change to **Applying changes**, then **Enabled**,
     normally within 30–60 seconds. You can continue with the next stage
     meanwhile.
   - If the status shows **Unable to confirm access**: check Native is running
     and that Native and the server come from the same release.

**Checkpoint:** the address matches, and the status shows **Enabled**.

### 2. Download and install the Windows plugin

6. **Console:** select **Download Windows x64 plugin** or **Download Windows
   ARM64 plugin**, matching this computer.
7. **Windows:** extract the ZIP. It creates one folder named
   `RokoRAG-ChatGPT-Local-<version>-windows-<architecture>`.
8. **Windows:** in PowerShell, go to that folder and run `.\install.ps1`.
   - You should see: the plugin installed for your Windows user. Other plugins
     are preserved.
   - If scripts are blocked by organisation policy, ask IT to install it. The
     executable is currently unsigned.
9. **ChatGPT Desktop:** quit and restart it, find **RokoRAG Local** in
   **Plugins**, enable it, and open a local **Work** thread.
10. **Console:** when the status shows **Enabled**, select **Continue to
    connection test**.

**Checkpoint:** **RokoRAG Local** is enabled in ChatGPT Desktop, and the Console
shows **3. Verify the local connection** with "Waiting for a successful
authenticated request."

### 3. Verify the local connection

11. **ChatGPT Desktop:** in the local Work thread, ask
    **"List my RokoRAG documents."** (or refresh the plugin's tools).
    - You should see: your browser open the RokoRAG sign-in page.
12. **Browser:** sign in with an account that has Personal approval authority.
    There is no approval code to copy.
    - You should see: the Console show "Windows identity verified" with the time of
      the request. The identity is Native's service account.
13. **Console:** check **This was my test request**, then select **Continue to
    search test**. If the request was not yours, select **Discard this request
    and test again**.

**Checkpoint:** the Console shows **4. Test search and document links**.

### 4. Test search and document links

14. **ChatGPT Desktop:** ask **"Search RokoRAG for [a document you know], and
    include its citation link."**
    - You should see: the Console show "Direct search succeeded."
15. **ChatGPT Desktop, then the browser:** open the citation link. A browser
    without a document session signs in first. Use a trusted browser, never a
    shared or public one.
    - If the Console says citation URLs are disabled, link testing is recorded as
      skipped; go to step 17.
16. **Console:** check **The expected document opened correctly**.
17. **Console:** select **Finish setup**.

**Checkpoint:** the Console shows "Setup complete. Your settings and test results
are saved."

## Updates and repair

In **Chat clients**, **ChatGPT Local → Manage connection** lets you test the
connection again, revoke access, disable it, or remove it.

- **Revoke access** makes every computer using ChatGPT Local sign in again.
  **Disable connection** also blocks new connections. **Remove** revokes access
  and deletes the setup entry. Native applies these within 30–60 seconds. Claude
  Local and remote connections are not affected. Old tokens never regain access
  if you add the connection again.
- **Update the plugin:** download and extract the new version and run its
  `.\install.ps1`. In **Plugins**, update or reinstall **RokoRAG Local**, then
  open a new local Work thread; a running thread keeps the old copy.
- **Server hostname changed:** repeat setup, download a new ZIP and run its
  installer again.
- **Remove the plugin:** run `.\uninstall.ps1` from the extracted ZIP and restart
  ChatGPT Desktop. This removes only the RokoRAG plugin; it does not turn off the
  server's direct HTTPS access.
- **No request appears:** check workstation DNS, certificate trust, that the
  plugin is enabled, that you are in a local Work thread, that the sign-in
  account has Personal approval authority, and that Native and the server come
  from the same release.

Sign-in tokens are saved for each Windows user, server and client, protected by
Windows DPAPI. They survive restarts and plugin updates; expired or revoked access
needs another browser sign-in. **Direct HTTPS settings** in Chat clients controls
all direct clients: turning it off blocks both Claude Local and ChatGPT Local.

<!-- assistant: before guiding, establish which wizard step and status the Console shows, the Windows architecture, and whether ChatGPT Desktop is using a local Work thread. Do not guide this plugin through remote OAuth callback registration. -->
