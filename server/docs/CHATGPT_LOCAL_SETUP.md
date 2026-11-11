# Connect ChatGPT Desktop to RokoRAG locally

ChatGPT Desktop can launch a RokoRAG plugin on your Windows computer. The plugin
connects to the RokoRAG server through its HTTPS address. It does not use the
Cloudflare tunnel or require ChatGPT's remote connector setup. ChatGPT still sends
conversation content and tool results to its cloud model.

This setup currently supports **Windows and Personal**. The plugin opens a browser
for RokoRAG login. An account with Personal approval authority authorizes access;
Native applies its configured Windows service account's file permissions. Mac and
organizational sign-in are not supported by this wizard.

## New setup

1. Install matching Native and server releases and complete server HTTPS setup.
   The wizard displays the **RokoRAG server address** saved during HTTPS setup.
   Use **Change server address** only if that address needs to change; this also
   updates the server certificate and MCP configuration. From the Windows
   computer running ChatGPT Desktop, check the hostname or IP with `ping`, then
   open that HTTPS Console address without a certificate warning. Some networks
   block ping even when HTTPS works. For a generated, self-signed, or private CA
   certificate, import its **public CA certificate** into Windows **Trusted Root
   Certification Authorities**. A generated certificate uses `local-ca.pem`.
   Never copy the CA private key or bypass certificate verification.
2. In RokoRAG Console, open **Chat clients → + Add chat client → ChatGPT → ChatGPT Desktop local plugin (Windows)**. Enter a connection name and click **Next**.
3. Under **1. HTTPS access**, click **Enable direct HTTPS access**, or **Start
   local setup** if it is already enabled. This setting is shared by local
   clients. Wait for the status to say **Enabled**. **Refresh status** checks
   immediately.
4. In Windows **Settings → System → About → System type**, find whether your
   computer is x64 or ARM64. Under **2. Download and install the Windows
   plugin**, download the matching ZIP. Extracting it creates one folder named
   `RokoRAG-ChatGPT-Local-<version>-windows-<architecture>`; the ZIP has the same
   base name. Open that folder.
5. In PowerShell, change to the versioned folder and run `./install.ps1`. The
   script copies the plugin into your user profile and adds it to your personal
   plugin marketplace. It preserves other marketplace entries and backs up an
   existing marketplace file. Organization policy may require IT installation.
   The executable is currently unsigned. No ChatGPT connector URL, JSON edits,
   OAuth approval code, or additional runtime is needed.
6. Quit and restart ChatGPT Desktop. Find **RokoRAG Local** in Plugins, enable
   it, and open a **local Work thread**. The plugin is available in Desktop
   local threads, not in ChatGPT web chat. See [OpenAI's plugin installation
   guide](https://developers.openai.com/plugins/build/plugins) if menus change.
7. In RokoRAG, click **Continue to connection test**. Ask ChatGPT Desktop to
   list your RokoRAG documents or refresh its tools. Sign in to RokoRAG in the
   browser that opens. There is no approval code to copy. RokoRAG will show the
   successful request's time and Native-verified Windows SID. Confirm **This
   was my test request**, then click **Continue to search test**.
8. Ask ChatGPT to search for a known document and include its citation link.
   Wait for **Direct search succeeded**. Open the citation. RokoRAG reuses the
   browser's Keycloak session; a different browser needs its own login before
   returning to the document. Use a trusted browser, never a shared or public
   computer. File permissions come from Native's service account.
9. Confirm the expected document opened and click **Finish setup**. If citation
   URLs are disabled, link testing is recorded as skipped. Closing the wizard
   does not discard saved steps.

## Repair and removal

On **Chat clients**, **ChatGPT Local → Manage connection** lets you resume setup,
test, revoke access, disable, or remove this connection. Revocation requires all
desktop installations using ChatGPT Local to sign in again; disabling also blocks
new connections. **Remove** deletes its setup entry and revokes access. Native
applies the change automatically, normally within 30-60 seconds. Claude Local and
remote connections keep their settings and permissions. Add ChatGPT Local again
through **Add chat client** when needed; old tokens will not regain access.

Return to **Chat clients → ChatGPT Local** to resume or
test the connection. If the server hostname changes, repeat setup, download a new
ZIP, and run its installer again. Restart ChatGPT Desktop after updating.

For a plugin update, download and extract the new version, then run its
`install.ps1`. The executable is copied into your user profile; the extracted
download folder can be moved or deleted afterwards. In Desktop's Plugins,
update or reinstall **RokoRAG Local** to refresh its cached copy, then open a
new local Work thread. Version **0.5.1** fixes the executable path rejected by
Desktop in version 0.5.0. Installing files alone does not update a running thread.

If no request appears, check workstation DNS, HTTPS certificate trust, plugin
enablement, local Work mode, Personal approval authority, and matching Native/server
versions. Tokens are saved per Windows user, server and client using Windows DPAPI.
They survive restarts and plugin updates. Refresh is silent; expired or revoked
authorization requires another browser login.

To remove the plugin, run `./uninstall.ps1` from the extracted ZIP and restart
ChatGPT Desktop. The script removes only this RokoRAG plugin entry and its user
installation. It does not disable the server's shared Direct HTTPS setting.

**Manage or repair this connection → Direct HTTPS settings** controls all direct
clients. Disabling that access blocks both Claude Local and ChatGPT Local; remote
Cloudflare connections are separate.

## Guidance for an AI helping the user

Ask which wizard step and status are displayed, the Windows architecture, whether
ChatGPT Desktop is using a local Work thread, and whether Native is on the same
computer. Use the exact screen and button names above. Do not request passwords,
approval codes, tokens, or private keys. Do not guide this plugin through remote
OAuth callback registration: the plugin manages its own local callback. Browser
document sessions are separate from plugin tokens. See
[Personal authorization](PERSONAL_CHAT_AUTHORIZATION.md).
