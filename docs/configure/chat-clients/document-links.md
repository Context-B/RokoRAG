# Open original documents from chat citations

See [security considerations](../../security/deployment-choices.md) for tunnel exposure, browser authorization,
public or shared browser risks, and the Console's administrative trust boundary.
For desktop proxy identity and why a citation needs its own browser session, see
[Windows MCP architecture](windows-mcp-authentication.md#citation-links-and-the-separate-browser-session).

Update both the Windows Native app and the Docker app, then run Docker setup/update
to apply the configuration migration and gateway changes.

1. Open **RokoRAG Console → Chat clients → Document link settings**. Document links are on
   by default. Leave **Custom document HTTPS address (optional)** blank to use the finalized
   Claude tunnel hostname, or enter an HTTPS origin whose ingress routes document
   requests to RokoRAG. Click **Save document link settings**.
2. Update the existing Cloudflare **Path** filter if you used the earlier setup
   instructions. Upgrading RokoRAG does not update this Cloudflare setting.
   Open **Cloudflare → Networking → Tunnels → your tunnel → Published application
   routes → your RokoRAG hostname → Edit**. Replace the **Path** field with:

   Use **Copy Path filter** in step 2 of the Chat clients wizard.

   Keep **Service type: HTTP** and **URL: mcp-claude:8025** (or
   `http://mcp-claude:8025` in a combined URL field), then click **Save**.
   Keep the unmatched route as HTTP 404. The added `/d/` paths serve citations;
   `/documents/` paths handle browser sessions; `/personal/` and `/identity/`
   handle Personal sign-in. Never expose the
   Console or `/api/` routes. Changing this filter requires no redeployment or
   Claude reconnection. If the route has no Path restriction, this filter change
   is not needed to enable citations.
   `/oauth/windows` is a legacy route and is disabled in Personal mode. Current
   Windows packages use OAuth and Personal login.
3. Ask Claude to find an indexed document and cite it. Search, list, and indexed-text
   results include `source_url`; **Get source document** can also obtain a link
   from a document ID. Refresh the client's tool discovery if the new tool is absent.
4. Click the citation. In **Personal**, RokoRAG reuses your browser's Keycloak
   session. If needed, sign in with an account that can authorize Personal access;
   the document then opens automatically. No approval code is required. See
   [Personal authorization](personal-sign-in.md).
5. With **Entra** organizational sign-in (SSO), sign in with the reader's account.
   Before first use, the administrator must add the exact HTTPS document origin
   followed by `/documents/callback` as a **Web** redirect URI on the existing
   Entra API application. The application must expose the existing delegated
   `rokorag.search` permission, and its application secret must already be
   configured in Native. Native performs code exchange and refresh; do not paste
   secrets, tokens, or approval codes into a chat conversation.

The browser has its own authorization. Connecting Claude does not authorize a new
browser, and sharing a citation does not share the sender's permissions. The URL
contains no token. Sessions last up to seven days and can survive a server restart.
Expired authorization returns to sign-in. The URL still identifies the
document, although deletion, movement, or re-indexing can make it unavailable.

In **Personal** mode, login grants the browser access as the
configured Native service account. It does not verify the browser user's own Windows SID.
Do not treat approving multiple users' browsers as per-user enterprise identity.
The local desktop proxy uses the same approval authority and service-account
permissions, with separate OAuth tokens.

PDF, plain-text and supported image files (PNG, JPEG, GIF, WebP, BMP, AVIF and ICO)
open inline; other file types download. These are
the current original files, not necessarily the exact versions used for an earlier
chat answer. `get_document` remains the tool for reading indexed text.

To sign out of a browser, open the document origin followed by
`/documents/session` and click **Sign out**. To revoke all browser sessions, open
**Document link settings → Manage browser sessions → Revoke all browser access**. Neither
action disconnects Claude. Turning document links off stops new URLs and disables
previously shared links; search and indexed text continue to work.

If Claude search works but a citation shows **This page can't be found / HTTP ERROR
404**, check the **Path** filter in step 2 first. The old filter allows MCP and
OAuth requests but excludes citation and browser sign-in paths. Save the expanded
filter and reopen the same citation. A RokoRAG
sign-in page means the route is reachable. **Document unavailable** can mean the
file is missing, the source is inactive, or the reader lacks permission. A service
unavailable response calls for checking Native connectivity and matching app
versions. Do not bypass authorization to diagnose a missing document.

MCP metadata is now filtered: filesystem/storage paths, OCR processing flags, and
internal identity fields are removed. Document IDs, display names, excerpts,
relevance scores, and continuation information remain available.
