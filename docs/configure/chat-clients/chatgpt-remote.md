<!-- doc: id=configure.chat-clients.chatgpt-remote; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Connect ChatGPT through a Cloudflare tunnel

ChatGPT on the web and in its apps reaches RokoRAG from OpenAI's cloud, through a
Cloudflare tunnel that RokoRAG runs. For ChatGPT Desktop on a Windows computer
that can reach the server directly, the [local plugin](chatgpt-local.md) avoids
the tunnel.

The tunnel publishes a few RokoRAG routes to the internet. RokoRAG authorizes
every request, but read [deployment choices](../../security/deployment-choices.md)
for what that exposure means. ChatGPT's model receives search results.

Each numbered step is one action. The stages match the four steps of the Console's
setup wizard, and each ends with a **Checkpoint**.

## Before you start

- RokoRAG is installed and the Console **Dashboard** shows a **Chat clients**
  tile. If it does not, your account needs the Pipeline administrator role.
- The installation uses Personal mode: **Chat clients → Configure chat identity**
  shows **Active identity mode: Single Windows user**.
- You have a Cloudflare account with a domain whose DNS Cloudflare manages, and
  permission to create tunnels.
- You have chosen a hostname for this connection, for example
  `chatgpt-rokorag.example.com`, and a tunnel for it. Use a different tunnel and
  hostname from any Claude connection.
- **Chat clients** does not already list a **ChatGPT Remote** connection. Only one
  is supported; if it exists, select **Manage connection** on it.

## Open the setup wizard

1. **Console:** on the Dashboard, select **Chat clients**, then
   **+ Add chat client**.
2. **Console:** set **Chat application** to **ChatGPT** and **Connection** to
   **Cloudflare tunnel**.
   - You should see: **Connection name** filled in as `ChatGPT - Cloudflare`.
3. **Console:** select **Next →**.

**Checkpoint:** the wizard opens at **1. Connect Cloudflare tunnel**.

## 1. Connect Cloudflare tunnel

4. **Cloudflare dashboard:** open **Networking → Tunnels**, then create a
   remotely managed tunnel or select one reserved for ChatGPT.
5. **Console:** paste the tunnel's ID into **Cloudflare tunnel ID**.
6. **Cloudflare dashboard:** open the tunnel's connector installation
   instructions and copy the installation command into a text editor. Keep only
   the token that follows `--token` or `cloudflared.exe service install`.
7. **Console:** paste the token into **Tunnel token**. Never paste it into a chat.
8. **Console:** leave **Enable this connection** checked and select
   **Save and verify**.
   - If Cloudflare rejects the token: check it belongs to this tunnel ID, then
     select **Replace token** and paste it again.

**Checkpoint:** **Verification results** reports an authenticated Cloudflare
connection, and **Next →** is available. Select **Next →**.

## 2. Configure and verify the Cloudflare route

9. **Cloudflare dashboard:** in **Networking → Tunnels**, select this tunnel,
   open **Published application routes**, and add a route (or edit the existing
   one).
10. **Cloudflare dashboard:** enter the values the wizard shows:
    - **Hostname:** your chosen subdomain on your Cloudflare-managed domain.
    - **Service type:** HTTP.
    - **Service URL:** select **Copy service address** and paste it (`mcp:8025`;
      use `http://mcp:8025` if the field asks for a scheme). Not Claude's
      `mcp-claude:8025`.
    - **Path:** select **Copy Path filter** and paste the entire value, replacing
      any existing expression.

    Save the route. Do not put a Cloudflare Access login in front of it.
11. **Console:** enter the hostname's HTTPS address in **Public address**, for
    example `https://chatgpt-rokorag.example.com`, without `/mcp`, and check the
    confirmation box.
12. **Console:** select **Save and verify public address**.
    - You should see: checks for Native acknowledgement, public DNS, HTTPS routing
      and OAuth discovery pass.
    - If verification returns HTTP 404: check the route's hostname, service URL
      and complete Path filter.

**Checkpoint:** all checks pass and **Next →** is available. Select **Next →**.

## 3. Connect or verify ChatGPT

13. **Console:** if this step shows **Check connection sign-in**, sign-in through
    this address is not ready yet. After a new or changed public address, run
    server setup again on the Linux host (`sudo ./setup.sh` in the release
    folder), check the route's Path filter, then select **Check sign-in** until it
    passes.
14. **Console:** select **Copy MCP URL**.
15. **ChatGPT:** open **Plugins**, select **+**, then **Add custom MCP server**.
    Choose **Server URL** and paste the MCP URL. Choose OAuth and dynamic client
    registration if asked. Read ChatGPT's trust warning, then create and install
    the plugin.
    - ChatGPT's menus change often. If these names differ, use its current way of
      adding a custom MCP server by URL.
16. **Browser:** when the RokoRAG sign-in page opens, sign in with an account that
    has Personal approval authority. You return to ChatGPT automatically.
17. **Console:** when **ChatGPT activity detected** appears, select
    **Yes, that was me** if you made that request.

**Checkpoint:** **Next →** is available. Select **Next →**.

## 4. Test search and document links

18. **ChatGPT:** ask it, using the RokoRAG plugin, to find a document you know is
    indexed.
19. **ChatGPT, then the browser:** open the original-document link in its answer
    (ask for it if none is shown). Sign in if the browser has no RokoRAG session.
20. **Console:** check **Verification results** for search, the original-document
    link, and delivery. If the expected original file opened correctly, select
    **Confirm and finish setup**.

**Checkpoint:** the Console shows "Setup complete. Search and document delivery
were observed, and you confirmed the expected document opened correctly."

## Repair or manage the connection

In **Chat clients**, the **ChatGPT Remote** card shows the tunnel status and
offers **Manage connection**, **Disable connection** and **Remove**, plus
**Confirm search test** while the search test is unconfirmed.

- **Token rejected:** replace only the token and select **Save and verify**.
- **Hostname changed:** update the Cloudflare route and the wizard's public
  address, then run server setup again on the Linux host. ChatGPT may need to
  authorize again.
- **Tools are out of date:** refresh or reconnect the plugin in ChatGPT, then
  select **Check again** in the wizard.

To make every ChatGPT connection authorize again, open **Manage connection** and
select **Revoke ChatGPT access**. This does not affect Claude or local
connections.

Upgrading from an older release removed connections that used the retired OpenAI
Secure MCP Tunnel: their IDs and credentials cannot be reused with Cloudflare.
Create a new ChatGPT connection as described above.
