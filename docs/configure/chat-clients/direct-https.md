<!-- doc: id=configure.chat-clients.direct-https; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Connect another MCP client over direct HTTPS

Any MCP client that supports HTTPS and OAuth sign-in can connect straight to the
server at `https://<server address>/mcp`, without a Cloudflare tunnel. For Claude
Desktop and ChatGPT Desktop on Windows, use their guided local setups instead:
[Claude Desktop](claude-local.md), [ChatGPT Desktop](chatgpt-local.md).

## Before you start

- The computer running the client reaches the server's HTTPS address and trusts
  its certificate; see
  [trust a generated certificate](../../install/https.md#trust-a-generated-certificate-on-a-workstation).
- The Console **Dashboard** shows a **Chat clients** tile (Pipeline administrator
  role).
- The installation uses Personal mode (**Single Windows user**). Direct access
  also supports Microsoft Entra; Okta is not supported here.
- You know whether the client needs a fixed callback (redirect) address. Its
  documentation says so if it does.

## Connect the client

1. **Console:** open `/admin/chat-clients/direct` on the Console address, for
   example `https://rokorag.example.com/admin/chat-clients/direct`.
   - You should see: the **Direct HTTPS access** page.
2. **Console:** under **Connection settings**, check **Enable direct HTTPS
   access** and select **Save access setting**.
   - You should see: the status change to **Applying changes**, then **Enabled**
     within about a minute. **Refresh status** checks immediately.
3. **Console:** if the client needs fixed callback addresses, open
   **Integration settings (advanced)**, enter an **Application name** and the
   **Application callback addresses** from the client's documentation (one per
   line), and select **Add integration**. HTTP callbacks are allowed only for
   loopback IP addresses such as `127.0.0.1`. Check **Allow changing ports for
   this application's loopback callbacks** only if the client requires it.
4. **Console:** under **MCP endpoint**, select **Copy URL**.
5. **Client:** add an MCP server with that URL, choosing OAuth sign-in.
6. **Browser:** when the RokoRAG sign-in page opens, sign in with an account that
   has Personal approval authority. There is no approval code to copy.

**Checkpoint:** the client lists RokoRAG's tools, a search returns a document you
know is indexed, and the connection appears under **Authorized connections** on
the **Direct HTTPS access** page.

## Manage direct connections

- **Rename a connection:** edit its **Connection name** under **Authorized
  connections** and select **Save name**.
- **Revoke one connection:** select **Revoke access** on it. It must sign in
  again; other connections keep working.
- **Turn off all direct access:** uncheck **Enable direct HTTPS access** and save.
  This also blocks Claude Desktop and ChatGPT Desktop local connections, but not
  Cloudflare connections.
- **Change an integration:** editing or removing it requires its connections to
  reconnect.

A reachable endpoint alone is not a working connection. Check a search, a document
the service account cannot read (it must stay hidden), an original-document link,
and that access stops after revocation.
