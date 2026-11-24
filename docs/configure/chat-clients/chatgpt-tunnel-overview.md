# Customer ChatGPT connection

ChatGPT connects to RokoRAG's HTTPS MCP service through a named Cloudflare tunnel.
Each customer installation owns its tunnel, hostname, and published application
route. The internal service address is `mcp:8025`; ChatGPT uses the public
`https://<hostname>/mcp` URL.

Configure and verify the connection under **Chat clients -> Add chat client ->
ChatGPT -> Cloudflare tunnel**. The [ChatGPT setup guide](chatgpt-remote.md) gives
the route values and browser sign-in steps. Native stores the tunnel token and
approves user access. Native also decides which source documents the approved
user may read.

The old OpenAI Secure MCP Tunnel integration was removed. An upgrade deletes
its saved ChatGPT connection and setup progress because the tunnel ID and
credential cannot be reused with Cloudflare. It does not remove Native provider
credentials that may be shared with other services.
