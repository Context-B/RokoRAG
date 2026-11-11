# Direct HTTPS MCP setup

Direct clients connect to the server HTTPS address at `/mcp`. Enable MCP and
Direct HTTPS access in **Chat clients → Direct HTTPS settings**. This endpoint
uses the existing HTTPS ingress; it does not require Cloudflare.

For Personal deployments, use the Console-generated local connector bundle and
sign in to RokoRAG in the browser. No approval code is entered in Console.
The shipped bridge uses `--oauth`; Windows authentication is an explicit enterprise
option, not the default Personal sign-in path.

- [Claude local setup](CLAUDE_LOCAL_SETUP.md)
- [ChatGPT local setup](CHATGPT_LOCAL_SETUP.md)
- [Personal authorization and connection origins](PERSONAL_CHAT_AUTHORIZATION.md)
- [Document links and browser sessions](SOURCE_DOCUMENTS.md)

Advanced clients require explicitly configured callback URLs. Loopback callbacks
use IP literals; variable ports require an explicit policy. Use the connection
list to rename or revoke a connection. Revocation requires that client to sign in
again and does not revoke unrelated remote connections. Console changes require
administrator sign-in and CSRF validation.

Verify tool discovery, an authorized search, a denied document, an original-document
link, restart and revocation. A reachable endpoint alone is not acceptance.
