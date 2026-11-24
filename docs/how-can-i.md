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

**Not what you need?**

- For Claude on the web or the Claude mobile app, or if this computer cannot
  reach the RokoRAG server directly, use a Cloudflare tunnel instead:
  [Connect Claude to your documents](../server/docs/CLAUDE_SETUP.md).
- For ChatGPT Desktop, see
  [Connect ChatGPT Desktop locally](../server/docs/CHATGPT_LOCAL_SETUP.md).
- If someone else administers RokoRAG and you want to use it from your own
  Claude Desktop, ask them. This task covers the administrator's setup.

**Before you start, check:**

1. RokoRAG is installed and you can sign in to the Console in a browser. If it
   is not installed yet, start with [Install RokoRAG](../server/GettingStarted.md).
2. On this computer, the Console opens over HTTPS **without** a certificate
   warning. If you see a warning, this computer must trust the server's
   certificate first: see
   [Before you start](../server/docs/CLAUDE_LOCAL_SETUP.md#before-you-start) in
   the setup guide and [HTTPS setup](../server/docs/HTTPS_SETUP.md#first-setup).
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
   in [Updates and repair](../server/docs/CLAUDE_LOCAL_SETUP.md#updates-and-repair).

**Follow** the five stages of
[Connect Claude Desktop to RokoRAG locally](../server/docs/CLAUDE_LOCAL_SETUP.md#new-setup):

1. [Open the local setup wizard](../server/docs/CLAUDE_LOCAL_SETUP.md#open-the-local-setup-wizard)
2. [1. HTTPS access](../server/docs/CLAUDE_LOCAL_SETUP.md#1-https-access)
3. [2. Download and install the Windows extension](../server/docs/CLAUDE_LOCAL_SETUP.md#2-download-and-install-the-windows-extension)
4. [3. Verify the local connection](../server/docs/CLAUDE_LOCAL_SETUP.md#3-verify-the-local-connection)
5. [4. Test search and document links](../server/docs/CLAUDE_LOCAL_SETUP.md#4-test-search-and-document-links)

**You're done when** the Console shows "Setup complete. Your settings and test
results are saved." after a successful search and, if citation links are
enabled, a citation link opened the document you expected.

**If something goes wrong,** start with the "If" lines under the step you are
on, then see
[Updates and repair](../server/docs/CLAUDE_LOCAL_SETUP.md#updates-and-repair).
Common causes: the extension is not enabled, this computer cannot reach the
server, this computer does not trust the server's certificate, Native and the
server come from different releases, or the browser sign-in used an account
without Personal approval authority.

**What next:**

- Open citation links in a browser:
  [Open original documents from chat citations](../server/docs/SOURCE_DOCUMENTS.md)
- Revoke, disable or remove Claude Desktop access:
  [Updates and repair](../server/docs/CLAUDE_LOCAL_SETUP.md#updates-and-repair)
- Connect ChatGPT Desktop:
  [Connect ChatGPT Desktop locally](../server/docs/CHATGPT_LOCAL_SETUP.md)

## Other tasks

These tasks have guides but are not yet written in the form above.

<!-- assistant: these guides are reference pages, not guided tasks. Follow START-HERE.md "When the documentation does not cover it". -->

| Task | Guide |
| --- | --- |
| Install RokoRAG | [GettingStarted.md](../server/GettingStarted.md), [PLATFORM_SETUP.md](../server/docs/PLATFORM_SETUP.md) |
| Set up or change HTTPS and certificates | [HTTPS_SETUP.md](../server/docs/HTTPS_SETUP.md) |
| Administrator sign-in and roles | [IDENTITY_SETUP.md](../server/docs/IDENTITY_SETUP.md) |
| Connect Claude through a Cloudflare tunnel | [CLAUDE_SETUP.md](../server/docs/CLAUDE_SETUP.md) |
| Connect ChatGPT through a Cloudflare tunnel | [CHATGPT_SETUP.md](../server/docs/CHATGPT_SETUP.md) |
| Connect ChatGPT Desktop locally | [CHATGPT_LOCAL_SETUP.md](../server/docs/CHATGPT_LOCAL_SETUP.md) |
| Connect another client over direct HTTPS | [DIRECT_MCP_SETUP.md](../server/docs/DIRECT_MCP_SETUP.md) |
| Open documents from citation links | [SOURCE_DOCUMENTS.md](../server/docs/SOURCE_DOCUMENTS.md) |
| Add AI model providers and models | [MODEL_SOURCES.md](../server/docs/MODEL_SOURCES.md) |
| Choose or change the embedding model | [EMBEDDING_MODELS.md](../server/docs/EMBEDDING_MODELS.md), [INDEX_MODEL_CHANGES.md](../server/docs/INDEX_MODEL_CHANGES.md) |
| Add watched folders and schedule indexing | [NATIVE_STORAGE_CONSOLE.md](../server/docs/NATIVE_STORAGE_CONSOLE.md) |
| Set up backups | [BACKUP_EXPORTS.md](../server/docs/BACKUP_EXPORTS.md) |
| Restore a backup | [RESTORE_BACKUP.md](../server/docs/RESTORE_BACKUP.md) |
| Replace or recover the Native pairing | [NATIVE_PAIRING.md](../server/docs/NATIVE_PAIRING.md) |
| Check the security audit log | [NATIVE_AUDIT.md](../server/docs/NATIVE_AUDIT.md) |
| Change a deployment setting | [SETTINGS.md](../server/deployment/swarm/SETTINGS.md) |
