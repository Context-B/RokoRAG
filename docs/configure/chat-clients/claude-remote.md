<!-- doc: id=configure.chat-clients.claude-remote; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Connect Claude through a Cloudflare tunnel

Claude on the web, the Claude mobile apps and Claude Desktop's standard connectors
reach RokoRAG from Anthropic's cloud, through a Cloudflare tunnel that RokoRAG
runs. Use this when people use Claude away from your network, or on devices
where a local extension is not possible. For Claude Desktop on a Windows computer
that can reach the server directly, the [local extension](claude-local.md) avoids
the tunnel.

The tunnel publishes a few RokoRAG routes to the internet. RokoRAG authorizes
every request, but read [deployment choices](../../security/deployment-choices.md)
for what that exposure means. Claude's model receives search results.

Each numbered step is one action. The stages match the four steps of the Console's
setup wizard, and each ends with a **Checkpoint**.

## Before you start

- RokoRAG is installed and the Console **Dashboard** shows a **Chat clients**
  tile. If it does not, your account needs the Pipeline administrator role.
- The installation uses Personal mode: **Chat clients → Configure chat identity**
  shows **Active identity mode: Single Windows user**. Enterprise sign-in for
  this connection has not been validated yet.
- You have a Cloudflare account with a domain whose DNS Cloudflare manages, and
  permission to create tunnels.
- You have chosen a hostname for this connection, for example
  `claude-rokorag.example.com`. Use a different hostname from any ChatGPT
  connection.
- **Chat clients** does not already list a **Claude Remote** connection. Only one
  is supported; if it exists, select **Resume setup** or **Review setup** on it.

## Open the setup wizard

1. **Console:** on the Dashboard, select **Chat clients**, then
   **+ Add chat client**.
2. **Console:** set **Chat application** to **Claude** and **Connection** to
   **Cloudflare tunnel**.
   - You should see: **Connection name** filled in as `Claude - Cloudflare`. You
     can change it.
3. **Console:** select **Next →**.

**Checkpoint:** the wizard opens at **1. Connect Cloudflare tunnel**.

## 1. Connect Cloudflare tunnel

4. **Cloudflare dashboard:** open **Networking → Tunnels**, then create a
   remotely managed tunnel or select one reserved for Claude.
5. **Console:** paste the tunnel's ID into **Cloudflare tunnel ID**.
6. **Cloudflare dashboard:** open the tunnel's connector installation
   instructions and copy the installation command into a text editor. Keep only
   the token: remove `cloudflared.exe service install` and anything else before
   it.
7. **Console:** paste the token into **Tunnel token**. Never paste it into a chat.
   RokoRAG runs the connector; do not install another one.
8. **Console:** leave **Enable this connection** checked and select
   **Save and verify**.
   - If Cloudflare rejects the token: check it belongs to this tunnel ID, then
     select **Replace token** and paste it again.

**Checkpoint:** **Verification results** reports an authenticated Cloudflare
connection, and **Next →** is available. A running process alone is not
success. Select **Next →**.

## 2. Configure and verify the Cloudflare route

9. **Cloudflare dashboard:** in **Networking → Tunnels**, select this tunnel,
   open **Published application routes**, and add a route (or edit the existing
   route for your RokoRAG hostname).
10. **Cloudflare dashboard:** enter the values the wizard shows:
    - **Hostname:** your chosen subdomain on your Cloudflare-managed domain.
    - **Service type:** HTTP.
    - **Service URL:** select **Copy service address** in the wizard and paste it
      (`mcp-claude:8025`; use `http://mcp-claude:8025` if the field asks for a
      scheme).
    - **Path:** select **Copy Path filter** and paste the entire value, replacing
      any existing expression.

    Save the route. Do not route this hostname to the Console or to Windows
    Native, and do not put a Cloudflare Access login in front of it: RokoRAG
    performs its own authorization.
11. **Console:** enter the HTTPS address of that hostname in **Public address**,
    for example `https://claude-rokorag.example.com`, without `/mcp`. Check the
    box confirming that a changed address may require Claude connectors to
    authorize again.
12. **Console:** select **Save and verify public address** (or **Verify Public
    Address** to retry a saved address).
    - You should see: checks for Native acknowledgement, public DNS, HTTPS routing
      and OAuth discovery pass.
    - If verification returns HTTP 404: check the route's hostname, service URL
      and complete Path filter. If they match, check that the server has been
      updated to the current release.
    - HTTP 401 or 403 on the public address usually means an extra access policy
      in front of the route.

**Checkpoint:** all checks pass and **Next →** is available. Select **Next →**.

## 3. Connect or verify Claude

13. **Console:** if this step shows **Check connection sign-in**, sign-in through
    this address is not ready yet. After a new or changed public address, run
    server setup again on the Linux host (`sudo ./setup.sh` in the release
    folder). Check that the route's Path filter is the complete value from
    step 2, then select **Check sign-in** until it passes.
14. **Console:** select **Copy MCP URL**. It is the public address followed by
    `/mcp`.
15. **Claude:** open **Settings → Customize**, select **Connectors**, then **+ Add**
    to add a custom connector. Paste the MCP URL. Where Claude offers them,
    choose **Sign in now** and **Register automatically**.
    - For a connector that already exists, refresh its tools or ask it something
      instead of adding a new one.
16. **Browser:** when the RokoRAG sign-in page opens, sign in with an account that
    has Personal approval authority. You return to Claude automatically; there is
    no code to copy.
17. **Console:** when **Claude activity detected** appears, select
    **Yes, that was me** if you made that request.

**Checkpoint:** **Next →** is available, after a successful token exchange or
your confirmation of a request. Select **Next →**.

If authorization fails or expires, select **Check again** in the wizard, then
reconnect the connector in Claude and authorize again. **Check again** starts a
new verification attempt; it does not remove existing access.

## 4. Test search and document links

18. **Claude:** ask Claude to find a document you know is indexed.
19. **Claude, then the browser:** open the original-document link in Claude's
    answer (ask for it if none is shown). The browser reuses its RokoRAG sign-in;
    if it has none, sign in and the document opens.
20. **Console:** check **Verification results** for search, the original-document
    link, and delivery. If the expected original file opened correctly, select
    **Confirm and finish setup**.

**Checkpoint:** the Console shows "Setup complete. Search and document delivery
were observed, and you confirmed the expected document opened correctly."

## Repair or manage the connection

In **Chat clients**, the **Claude Remote** card offers **Resume setup** (or
**Review setup**), **Manage connection**, **Disable connection** and **Remove**.
The wizard shows the failed or incomplete stage. **Technical details** shows
diagnostics with a **Copy diagnostics** button. **Back** lets you correct earlier
settings; saving a change invalidates that stage's verification. **Close** keeps
your progress.

Do not replace credentials just because a later stage fails:

- **Cloudflare connection fails:** if Cloudflare rejects the token, replace it and
  select **Save and verify**. If the connection stays unconfirmed, check the
  server's outbound internet access.
- **Native acknowledgement fails:** check that Native is running and paired. An
  old acknowledgement does not count.
- **Public address fails:** check the DNS record, the route's service URL and the
  complete Path filter. A failed attempt stays labelled as the previous attempt
  until you verify again.
- **Claude authorization fails:** check that the MCP URL matches the verified
  public address. Refresh tools on the existing connector first; reconnect and
  authorize again if that fails.
- **Search or document link fails:** a working tunnel does not prove search.
  Check the document is indexed and readable by Native's service account. A
  citation showing HTTP 404 usually means an incomplete Path filter.

To make every Claude connector authorize again, for example after a suspected
misuse, open **Manage connection** and select **Revoke Claude access**. This does
not affect local or ChatGPT connections.

## What the names mean

| Name | Purpose |
| --- | --- |
| Cloudflare tunnel ID and token | Connect RokoRAG's tunnel connector to Cloudflare. The token is stored only by RokoRAG and Native. |
| Public address | The HTTPS address of this connection, such as `https://claude-rokorag.example.com`. |
| MCP URL | The public address followed by `/mcp`, entered in Claude. |
| Access token | Issued after sign-in and sent by Claude with each request. It is separate from the Cloudflare token. |
| Browser session | Lets a browser open original-document links. It is separate from Claude's access. |
