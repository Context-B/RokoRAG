<!-- doc: id=how-can-i; audience=RokoRAG users and AI assistants; applies_to=RokoRAG pre-release (documentation reorganisation in progress); reviewed=2026-11-24 -->

# How can I…

Each section below is a task, written as the question you might ask. Check the
items under **Before you start**, then follow the stages in order. Each stage
ends with a checkpoint, so you know it worked before you move on.

If your task is not listed, see [Other tasks](#other-tasks).

## Connect chat clients

### How can I use RokoRAG from Claude Desktop on my Windows PC?

<!-- assistant: task id goal.connect-claude-desktop-local. Also asked as: "add the RokoRAG extension to Claude"; "connect Claude Desktop locally"; "use Claude without Cloudflare"; "search my documents from Claude Desktop"; "install the .mcpb file". Do not assume the user's role or the installation's identity mode: ask whether they set up RokoRAG's chat connections themselves, and use check 2 to confirm the mode. -->

Connect the Claude Desktop app on a Windows computer directly to your RokoRAG
server over HTTPS, without a Cloudflare tunnel. Claude's model still runs in the
cloud and receives search results.

**This is for:** the person who sets up chat connections for a RokoRAG
installation, working at the Windows computer (x64 or ARM64) that runs Claude
Desktop. The installation must use Personal mode, which the Console calls
**Single Windows user**. This connection is not available on macOS or for
enterprise (organizational) sign-in.

In Personal mode, everyone you connect can read every document that Native's
Windows service account can read. Connect only people who should have that
access.

**Not what you need?**

- For Claude on the web or the Claude mobile app, or if this computer cannot
  reach the RokoRAG server directly, use a Cloudflare tunnel instead:
  [Connect Claude to your documents](configure/chat-clients/claude-remote.md).
- For ChatGPT Desktop, see
  [Connect ChatGPT Desktop locally](configure/chat-clients/chatgpt-local.md).
- If someone else administers RokoRAG and you want to use it from your own
  Claude Desktop, ask them to connect you. This task covers the
  administrator's setup; a task for connecting additional people is not
  written yet.

**Before you start, check:**

1. RokoRAG is installed and you can sign in to the Console in a browser. If it
   is not installed yet, start with [Install RokoRAG](install/install.md).
2. On this computer, the Console opens over HTTPS **without** a certificate
   warning. If you see a warning, this computer must trust the server's
   certificate first: see
   [Before you start](configure/chat-clients/claude-local.md#before-you-start) in
   the setup guide and [HTTPS setup](install/https.md#first-setup).
   Never bypass the warning or copy the CA private key.
3. The Console **Dashboard** shows a **Chat clients** tile. If it does not, ask
   an Identity administrator to give your account the Pipeline administrator
   role.
4. The installation uses Personal mode: in the Console, **Chat clients →
   Configure chat identity** shows **Active identity mode: Single Windows user**.
   If it shows **Microsoft Entra** or **Legacy Okta**, this connection is not
   available for your installation.
5. You know whether Windows is x64 or ARM64: **Settings → System → About →
   System type**.
6. **Chat clients** does not already list a **Claude Local** connection. If it
   does, do not add another; select **Resume setup** on it instead, as described
   in [Updates and repair](configure/chat-clients/claude-local.md#updates-and-repair).

**Follow** the five stages of
[Connect Claude Desktop to RokoRAG locally](configure/chat-clients/claude-local.md#new-setup):

1. [Open the local setup wizard](configure/chat-clients/claude-local.md#open-the-local-setup-wizard)
2. [1. HTTPS access](configure/chat-clients/claude-local.md#1-https-access)
3. [2. Download and install the Windows extension](configure/chat-clients/claude-local.md#2-download-and-install-the-windows-extension)
4. [3. Verify the local connection](configure/chat-clients/claude-local.md#3-verify-the-local-connection)
5. [4. Test search and document links](configure/chat-clients/claude-local.md#4-test-search-and-document-links)

**You're done when** the Console shows "Setup complete. Your settings and test
results are saved." after a successful search and, if citation links are
enabled, a citation link opened the document you expected.

**If something goes wrong,** start with the "If" lines under the step you are
on, then see
[Updates and repair](configure/chat-clients/claude-local.md#updates-and-repair).
Common causes: the extension is not enabled, this computer cannot reach the
server, this computer does not trust the server's certificate, Native and the
server come from different releases, or the browser sign-in used an account
without Personal approval authority.

**What next:**

- Open citation links in a browser:
  [Open original documents from chat citations](configure/chat-clients/document-links.md)
- Revoke, disable or remove Claude Desktop access:
  [Updates and repair](configure/chat-clients/claude-local.md#updates-and-repair)
- Connect ChatGPT Desktop:
  [Connect ChatGPT Desktop locally](configure/chat-clients/chatgpt-local.md)

## Other tasks

These tasks have guides but are not yet written in the form above.

<!-- assistant: these guides are reference pages, not guided tasks. Follow START-HERE.md "When the documentation does not cover it". -->

| Task | Guide |
| --- | --- |
| Install RokoRAG | [install.md](install/install.md), [platform-setup.md](install/platform-setup.md) |
| Set up or change HTTPS and certificates | [https.md](install/https.md) |
| Administrator sign-in and roles | [administrator-sign-in.md](configure/administrator-sign-in.md) |
| Connect Claude through a Cloudflare tunnel | [claude-remote.md](configure/chat-clients/claude-remote.md) |
| Connect ChatGPT through a Cloudflare tunnel | [chatgpt-remote.md](configure/chat-clients/chatgpt-remote.md) |
| Connect ChatGPT Desktop locally | [chatgpt-local.md](configure/chat-clients/chatgpt-local.md) |
| Connect another client over direct HTTPS | [direct-https.md](configure/chat-clients/direct-https.md) |
| Open documents from citation links | [document-links.md](configure/chat-clients/document-links.md) |
| Add AI model providers and models | [model-sources.md](configure/models/model-sources.md) |
| Choose or change the embedding model | [embedding-models.md](configure/models/embedding-models.md), [index-rebuilds.md](configure/models/index-rebuilds.md) |
| Add watched folders and schedule indexing | [watched-folders.md](configure/watched-folders.md) |
| Set up backups | [backup-exports.md](operate/backup-exports.md) |
| Restore a backup | [restore-backup.md](operate/restore-backup.md) |
| Replace or recover the Native pairing | [native-pairing.md](operate/native-pairing.md) |
| Check the security audit log | [audit.md](operate/audit.md) |
| Change a deployment setting | [settings.md](reference/settings.md) |
