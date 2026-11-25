<!-- doc: id=reference.terms; audience=RokoRAG users, AI assistants and documentation writers; applies_to=RokoRAG pre-release (documentation reorganisation in progress); reviewed=2026-11-24 -->

# Terms

Each concept has one name in the documentation. Older pages, some screens and
everyday speech use other names; they are listed under **Also called**.

<!-- assistant: answer using the documentation name, but use the exact screen label when telling the user what to click. Use the Also called column to recognise what the user means. -->

## Machines and components

| Name | Meaning | Also called |
| --- | --- | --- |
| **RokoRAG** | The whole product. Machine identifiers use `rokorag`. | RAG, RokoRAG server |
| **Native** | The Windows service (`RokoRAGNativeAgent`) that stores credentials, checks Windows file permissions and reads source files. | Native Agent, Native App, Windows Agent, Native service, Windows Native |
| **Windows Native host** | The Windows computer running Native. | Windows host, Native machine |
| **Docker application** | The RokoRAG services that run in Docker Swarm on the Linux host: indexing, search, the Console and chat connections. | Docker app, server, application |
| **Linux host** | The Linux computer, or Linux VM, running the Docker application. | Docker host, Linux Docker host, server host |
| **Workstation** | A user's own computer, for example one running Claude Desktop or a browser. | client machine, PC |
| **Console** | RokoRAG's web administration UI at the installation's HTTPS address. | admin console, web UI, dashboard |
| **Release bundles** | The matching pair of installers for one release: the Windows Native ZIP and the Linux Docker TAR. | installers, packages, archives |
| **Server setup** | Running `sudo ./setup.sh` on the Linux host. Rerunning it applies changes and repairs. | Linux setup, installer, deploy |
| **Windows setup** | Running `./setup.ps1` as administrator on the Windows Native host. | Native setup |

## Trust and connections between the machines

| Name | Meaning | Also called |
| --- | --- | --- |
| **Pairing** | The one-time trust set-up between Native and the Docker application. | enrollment, registration |
| **Pairing code** | A secret code created on the Windows Native host and pasted into server setup. It expires after 30 minutes. Never share it in a chat. | enrollment code |
| **Server address** | The HTTPS hostname or IP address of the Linux host, chosen during server setup. | hostname, Console URL, HTTPS address |

## Sign-in and roles

| Name | Meaning | Also called |
| --- | --- | --- |
| **Administrator sign-in** | Signing in to the Console. Accounts and roles are managed in Keycloak. | login, Keycloak login |
| **Local accounts** | Administrator accounts stored in RokoRAG's own Keycloak, with a required authenticator app. | standalone accounts |
| **Enterprise sign-in** | Administrator sign-in delegated to the organisation's identity provider. | federation, SSO, organizational sign-in |
| **Identity administrator** | Role `rokorag-identity-admin`: manages users, roles and sign-in settings. | identity admin |
| **Pipeline administrator** | Role `rokorag-pipeline-admin`: models, providers, backups and restore, HTTPS and chat connections. | pipeline admin |
| **Indexing administrator** | Role `rokorag-indexing-admin`: watched folders, indexing settings and indexing operations. | indexing admin |
| **Personal approver** | Role `rokorag-personal-approver`: may approve chat-client and browser access in Personal mode. | approver |

## How chat clients and browsers get document access

| Name | Meaning | Also called |
| --- | --- | --- |
| **Personal mode** | Every approved chat client and browser, whoever uses it, reads documents with the file permissions of Native's Windows service account. A Personal approver signs in to approve each connection. "Personal" describes the intended use, not a limit on the number of people. The Console labels this mode **Single Windows user**, meaning one Windows identity (the service account), not one person. The deployment setting is `MCP_IDENTITY_MODE=native_single_user`. | Single Windows user, Personal sign-in |
| **Enterprise identity** | Each user's own organisational identity decides which documents they may see. Microsoft Entra is the provider; a legacy Okta mode exists for Claude only. Live acceptance of enterprise identity is still pending. | Entra mode, organizational identity |
| **Native service account** | The Windows account Native runs as. In Personal mode its file permissions decide what can be read. | runtime account, service account |
| **Chat client** | An AI chat application connected to RokoRAG, such as Claude or ChatGPT. | connector, plugin, extension |
| **Remote connection** | A chat client that reaches RokoRAG through a Cloudflare tunnel. | Cloudflare connection, tunnel connection |
| **Local connection** | A desktop chat client on a Windows workstation that reaches the server address directly: the Claude Desktop extension (`.mcpb`) or the ChatGPT Desktop plugin. | local extension, local plugin, Claude Local, ChatGPT Local |
| **Direct HTTPS** | RokoRAG's MCP endpoint at `https://<server address>/mcp`, used by local connections and other direct clients. | direct MCP |
| **Citation link** | A link in a chat answer that opens the original document. It contains no access token; the browser signs in separately. | document link, source link |
| **Browser session** | The sign-in that lets one browser open citation links. Separate from the chat client's access. | document session |

## Documents and indexing

| Name | Meaning | Also called |
| --- | --- | --- |
| **Watched folder** | A folder on a Native-accessible source that RokoRAG indexes. | source, root, watched root |
| **Sync** | A scan that indexes new, changed and deleted files in a watched folder. | scan, incremental index |
| **Full re-index** | Reprocessing every file in a watched folder. | rebuild, re-index |
| **Embedding model** | The model that turns text into vectors for search. Changing it rebuilds the index. | embeddings |

## Retired terms

These describe features that no longer exist. Older notes or instructions may
still mention them.

<!-- assistant: if a user mentions one of these, explain that it was replaced and continue with the current procedure. Never suggest using a retired feature. -->

| Retired term | Replaced by |
| --- | --- |
| Approval code | Browser sign-in by a Personal approver |
| Pairing token, registration file, SPIRE | Pairing code |
| No-auth mode | Administrator sign-in is always required |
| OpenAI Secure MCP Tunnel | Remote connection through a Cloudflare tunnel |
| Temporal | Not user-visible; indexing work is queued internally |
| Databasus | Backups configured in the Console |
