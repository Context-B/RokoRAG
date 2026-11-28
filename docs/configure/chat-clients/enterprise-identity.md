<!-- doc: id=configure.chat-clients.enterprise-identity; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Enterprise identity for chat clients (Microsoft Entra)

**Status:** implemented and covered by automated tests, but not yet accepted with
real ChatGPT, Claude and Entra tenants, including token renewal. Test it in a
non-production tenant first.

In enterprise identity mode, each person's own organisational identity decides
which documents they can see, instead of Native's service account. Native turns
each caller's Entra token into their Active Directory security identifier (SID)
and checks Windows file permissions for that user.

## How it works

- One installation-wide setting chooses the mode for every chat client:
  `MCP_IDENTITY_MODE=native_single_user` (Personal) or `entra`. You choose it at
  the **Chat identity mode** question during server setup; the Console cannot
  switch it.
- The Docker application finds candidate results in its index, then sends their
  source and relative paths, with the caller's token, to Native. Native resolves
  the user's SID, checks read access to each file, and returns a decision for
  each. Anything without an explicit allow is excluded before the answer is
  assembled. Neither the SID nor the Graph token is returned to Docker.
- Keep `MCP_AUTH_MODE=native_single_user` (the transport setting) and
  `MCP_DOCUMENT_AUTHZ_STUB=false`.

## Set up Entra

1. **Entra:** register a single-tenant RokoRAG API application. Request v2 access
   tokens, expose the delegated scope `rokorag.search` under
   `api://<API client ID>`, grant delegated Graph `User.Read` with administrator
   consent, and create a client secret.
2. **Entra:** register a separate OAuth client for Claude and for ChatGPT, grant
   each the `rokorag.search` scope, and assign permitted users or groups. Claude's
   redirect URI is `https://claude.ai/api/mcp/auth_callback`; copy ChatGPT's exact
   redirect URI from its connector management page. Group-based assignment may
   need additional Entra licensing.
3. **Linux host:** run server setup and choose **2** (Entra) at **Chat identity
   mode**. Switching back to Personal later asks for a separate confirmation; the
   saved Entra details are kept.
4. **Console:** open **Chat clients → Configure chat identity** and enter the
   tenant ID, the RokoRAG API application ID and its client secret. Keep
   **SID cache lifetime** at 30 minutes unless your organisation chooses
   otherwise. Saving stores the details; it does not prove the connection works.
5. **Chat clients:** configure each connector with its registered OAuth client.
   In ChatGPT, enter the client ID and secret as predefined OAuth credentials;
   RokoRAG offers no dynamic registration with Entra. Each connector obtains its
   own RokoRAG token, so a first connector sign-in may be needed.
6. **Test:** use AD-synchronised test users with different document permissions.
   Cloud-only users without an AD SID are denied.

For citation links in Entra mode, add the exact document address followed by
`/documents/callback` as a **Web** redirect URI on the RokoRAG API application.
For direct HTTPS clients, use a separate Entra API application, configured from
the **Direct HTTPS access** page.

## Caching and revocation

- Native caches each user's SID for 30 minutes from a successful lookup (up to
  200,000 entries); cache hits do not extend it. Every request still needs a
  valid token, and file access is checked every time. The cache is cleared on
  restart and when settings change. An expired SID is never used if a lookup
  fails.
- Provider calls have an eight-second budget. Directory and key requests retry
  once on HTTP 429 or 503 only when the provider asks for a delay of one second or
  less.
- Provider secrets stay in Windows Credential Manager. Blank secret fields keep
  the stored secret for an unchanged configuration; enter secrets again when you
  change the binding.
- Disabling a user in Entra is authoritative, but existing valid tokens and cached
  SIDs can outlive the change by up to their lifetimes. **Revoke chat access**
  clears the cache but cannot revoke Entra-issued tokens: remove the user's
  assignment in Entra, or disable the connection, to stop future access.
