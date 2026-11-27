<!-- doc: id=configure.chat-clients; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Chat clients

A chat client is an AI chat application, such as Claude or ChatGPT, connected to
RokoRAG so it can search your indexed documents and open the originals. RokoRAG
gives it these tools: `search`, `list_collections`, `list_documents`,
`get_document` and `get_source_document`. The chat application's model runs in its
provider's cloud and receives the search results it asks for.

## Choose a connection

| You want to use | From | Connection | Guide |
| --- | --- | --- | --- |
| Claude Desktop | a Windows computer that can reach the RokoRAG server | Local extension | [Claude Desktop locally](claude-local.md) |
| Claude (web, mobile apps or Desktop) | anywhere | Cloudflare tunnel | [Claude through a Cloudflare tunnel](claude-remote.md) |
| ChatGPT Desktop | a Windows computer that can reach the RokoRAG server | Local plugin | [ChatGPT Desktop locally](chatgpt-local.md) |
| ChatGPT (web or apps) | anywhere | Cloudflare tunnel | [ChatGPT through a Cloudflare tunnel](chatgpt-remote.md) |
| Another MCP client | a computer that can reach the server | Direct HTTPS | [Direct HTTPS](direct-https.md) |

Each chat application can have one local connection and one Cloudflare connection
at the same time.

- **Local connections** need no Cloudflare account and publish nothing to the
  internet. The computer must reach the server's HTTPS address and trust its
  certificate.
- **Cloudflare connections** work from anywhere, but publish a few RokoRAG routes
  to the internet through a tunnel you create in Cloudflare. Each needs its own
  tunnel and hostname on a domain whose DNS Cloudflare manages. See
  [deployment choices](../../security/deployment-choices.md) for the security
  difference.

Every guide on this page requires Personal mode (shown in the Console as
**Single Windows user**) and a Console account with the Pipeline administrator
role. For organisational sign-in, see [enterprise identity](enterprise-identity.md).

## How access works

- When a chat client first connects, it opens a RokoRAG sign-in page. Someone with
  Personal approval authority signs in to approve it. There is no code to copy.
- In Personal mode, every approved connection reads documents with the file
  permissions of Native's Windows service account, whoever uses it.
- Each connection has its own access, so revoking one does not affect the others.
- Opening an original document from a citation link needs a separate sign-in in
  that browser.

[Personal sign-in and document access](personal-sign-in.md) explains this in
detail, including how to connect more people.

## Manage connections

The Console's **Chat clients** page lists each connection as a card, for example
**Claude Local** or **Claude Remote**, with buttons to resume or review setup,
manage, disable or remove it. The page also links to:

| Link | Use it to |
| --- | --- |
| **Configure chat identity** | See the active identity mode; store Entra details for enterprise identity. |
| **Approve browser access** | Read how browsers sign in to open citation links. Nothing needs approving here; the page is kept for older instructions. |
| **Document link settings** | Turn citation links on or off, set their address, and revoke browser sessions. |

The **Direct HTTPS access** page turns direct access on or off for every local and
direct client at once, and lists their authorized connections; Cloudflare
connections are separate. Open it at `/admin/chat-clients/direct` on the Console
address, or through **Direct HTTPS settings** inside a local connection's wizard.

## What a working connection means

A reachable address alone does not prove anything. Each setup guide ends only
when the chat client has found a document you chose and opened its original. For
full acceptance of an installation, also check that a document the service
account cannot read stays hidden, and that access survives a restart and stops
after revocation.

The [search API reference](../../reference/search-api.md) describes each tool's
parameters, limits and failures.
