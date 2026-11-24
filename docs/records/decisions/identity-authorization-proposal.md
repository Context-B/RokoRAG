# Identity and authorization proposal

> Historical design/validation record. Statements of proposed or then-current behavior
> below are not the current runtime contract. Use [Personal sign-in](../../configure/chat-clients/personal-sign-in.md) and [security](../../security/deployment-choices.md).
> Use the current operator guides and release-specific acceptance evidence when assessing deployment readiness.

**Status: Implementation in progress; not an end-to-end replacement yet.** Updated 2026-11-03.

This document combines the original deployment-profile and authorization plan with
the subsequent callback, security, and acceptance clarifications. It is a design
record for developers, administrators, and AI assistants helping with RokoRAG.
It does not instruct an operator to change an existing installation yet.

## Purpose and current behavior

Support enterprises with on-premises Windows documents protected by AD permissions,
including AD identities synchronized to Entra, and individuals exploring their own
documents and photos without a domain. Cloud-only Entra document architectures are
outside this proposal's enterprise scope.

Currently, Single Windows user remote connectors use Native's OAuth authorization
page to display an approval code. The user copies it into the Console, approves
the request, and returns to the authorization page to complete the OAuth callback.
Claude exchanges a separate OAuth authorization code for access and refresh tokens.
Citation browsers have their own approval code and session. The explicit development
no-auth Console configuration bypasses the administrator-session check for approval.
Local Windows bridges currently prove Windows identity through Native.

The proposed replacement requires sign-in for administrative and application access,
including Personal. Users should not find a separate approval screen or copy codes.
Browser login and connector authorization remain distinct sessions, but follow the
same identity and document-permission policy.

## Deployment profiles

| Aspect | Hybrid AD and Entra | On-premises AD | Personal |
| --- | --- | --- | --- |
| Intended installation | Enterprise with on-premises Windows files and AD users synchronized to Entra | Enterprise with AD and no Entra requirement | One person with no domain |
| Administrator sign-in | Keycloak brokering Entra | Keycloak federated to AD | Standalone Keycloak local account |
| Connector authorization server | Entra | Keycloak federated to AD | RokoRAG OAuth registration/authorization front end backed by Keycloak local login; exact issuer arrangement remains to be specified |
| Application-user sign-in | Connector OAuth with organizational sign-in; reuse the Entra session where policy allows | Connector OAuth with Keycloak login; Kerberos/SPNEGO where configured | Connector OAuth with Keycloak login and owner-role enforcement |
| Effective file identity | Authenticated user's AD SID, resolved server-side through the supported Entra/Graph integration | Authenticated user's AD SID, resolved server-side from LDAP objectSid | Explicitly configured Windows owner/service account identity |
| Document permissions | Each user's Windows permissions | Each user's Windows permissions | The bound owner's Windows permissions, still enforced by Native |
| Intended clients | Browser and desktop, Windows and Mac | Browser and desktop, Windows and Mac | Browser and desktop, Windows and Mac |
| Native host | Domain-joined | Domain-joined | Windows host; no domain required |

Mac support in this table is proposed capability, not a statement that the current
Windows bridge runs on Mac. A local Mac bridge still needs implementation and testing.

Administrators and application users can use the same identity infrastructure with
different roles. Administrative privileges do not grant another user's document
permissions. In Personal, bind the local Keycloak owner to the Windows file identity
explicitly; changing the Native service account must not silently change this binding.

Administrators always sign in through Keycloak, whether it is standalone or federated.
This supersedes the earlier preference for direct Entra administration. Hybrid connector
OAuth still uses Entra; that is separate from administrator sign-in.

## Agreed principles

- Local and remote connections establish exactly the same user identity and apply
  the same file permissions. Transport changes reachability, not authorization.
- Keep both local desktop bridges and remote connectors. Remove the separate local
  desktop identity mode; local agents use the deployment's OAuth identity policy.
- Select one connector authorization server at installation. Never try several
  issuers in succession when validation fails. Any later change requires an explicit
  migration, not automatic fallback.
- A SID is an identifier, not a credential, and grants no access by itself. It also
  exposes internal identity information, so keep SIDs out of client-facing tokens.
- Validate the token's issuer, signature, audience, expiry and required scopes.
  Resolve its authenticated subject to a SID using trusted directory information or
  the explicit Personal binding. A client cannot supply or override its effective SID.
- Send the verified identity to Native only over the protected internal connection.
  A signed, short-lived internal assertion may carry the SID; specify its audience,
  lifetime and validation before implementation. Native still enforces file permissions.
- Deny access when identity resolution fails. Never substitute the service account
  for an enterprise user. For an unsynced Entra account, display:
  **Your account is not linked to on-premises Active Directory.**
- Keep authentication/mapping failures distinct from a successful search with no
  matches. Unavailable directory services produce a service error, not empty success.
- Require login for the Console and citation browser, including Personal. The proposed
  development default is the stricter option: no login bypass, even on localhost.
  Isolated automated test fixtures are not a deployable no-auth mode.
- Retain Native-to-server pairing and authentication. It establishes installation
  trust and is unrelated to end-user connector approval.

## Proposed user and request flows

### Administrator sign-in

An administrator opens the Console and signs into the selected provider. RokoRAG
checks the administrative role before exposing configuration or management actions.
An existing provider session may avoid another credential prompt. Ordinary application
users do not need administrator approval for each desktop or connector.

### Connector authorization

1. The client discovers the protected resource and its selected authorization server.
2. Registration or predefined client configuration establishes permitted callbacks
   under the deployment allowlist. Client names alone do not establish trust.
3. Validate the authorization request's client, callback, resource, scopes and PKCE
   S256 challenge. Preserve the original transaction through sign-in.
4. Authenticate using Entra or Keycloak. Enforce the Personal owner role before
   granting access under the configured Windows identity.
5. Complete the validated request using a single-use, short-lived authorization code.
   The client redeems it using its PKCE verifier and the bound redirect URI.
6. Issue tokens with no Windows SID. Subsequent MCP requests validate the token and
   resolve the subject server-side before Native authorizes document access.

The intended experience has no additional RokoRAG consent screen and no pasted
approval code. Personal approval authority is defined below.

Existing organizational sessions and administrator consent can reduce interaction,
but do not promise silent sign-in when policy requires MFA or another user action.
Kerberos/SPNEGO also requires appropriate browser configuration.

Personal requires fresh Keycloak login during the authorizing exchange. Bind that
exchange to the browser session and validate the ID token's authentication time.
Routine queries and refresh-token exchanges do not require another login. This does
not, by itself, establish ownership of the initiating chat-client account.

Never place access tokens, refresh tokens or browser session tokens in URLs. Use
authorization headers, secure HttpOnly cookies and protocol-required POST bodies.
The OAuth redirect carries a short-lived, single-use authorization code protected by
PKCE, not an access token. Keep callback query strings out of logs.

### Searches and source documents

Resolve identity consistently for search, document listing, indexed-text retrieval,
and original-file delivery. Native applies the effective user's Windows permissions.
Directory mapping may be cached for a bounded period; its lifetime and invalidation
are implementation decisions, not permission to retain revoked access indefinitely.

### Citation browser sign-in

The citation points to the server address appropriate to the connection. The browser
opens it, signs in if necessary, and returns to the requested document. A valid browser
session avoids repeat login. Do not transfer MCP bearer tokens in citation URLs or
automatically treat the browser as authenticated because the connector has a token.

Browser document access follows the same profile and effective-identity policy as
MCP access. An enterprise browser signed in as a different user receives that user's
permissions, never the permissions of the person who shared the link. In Personal,
only an authorized owner login obtains the bound Windows identity's access.

A citation browser can reach an internal address through LAN or VPN. A cloud connector
needs its MCP and relevant OAuth endpoints reachable from that cloud service. Identify
browser-facing and client-facing OAuth endpoints before publishing Keycloak routes;
do not assume every browser needs a public tunnel or expose the Console for this purpose.

### Renewal, logout and revocation

Clients renew tokens through the selected authorization server. Expired, revoked or
invalid tokens are rejected with an authentication error. Document connector disconnect,
browser logout, user disablement and administrative revocation separately, including
which sessions each terminates. Specify refresh-token handling, session lifetimes and
revocation propagation before implementation. Retain auditable authenticated-user and
effective-file-identity information on the protected server side.

## Callback allowlist

Ship configurable defaults so administrators can remove providers, update changed
callbacks or add approved clients without a software release. Registration eligibility
and redirect matching are separate: a permitted pattern can admit a concrete callback
at registration; authorization and redemption must match that registered URI exactly,
apart from the explicitly supported loopback-port rule. Bind the selected concrete URI
to each authorization code and require it at redemption.

| Client | Proposed default | Matching policy |
| --- | --- | --- |
| Claude | https://claude.ai/api/mcp/auth_callback | Exact URI |
| Claude alternate domain | https://claude.com/api/mcp/auth_callback | Exact URI; retain both domains |
| ChatGPT stable | https://chatgpt.com/connector_platform_oauth_redirect | Exact URI; not merely a legacy callback |
| ChatGPT per-connector | https://chatgpt.com/connector/oauth/{callback_id} | Fixed scheme, host and path prefix; exactly one nonempty variable final segment at registration |
| Claude Code and local agents | http://localhost:{port}/callback | Explicit loopback host and path; variable valid port under local-client policy |

Support explicit loopback IP entries such as `127.0.0.1` and `[::1]` where the client
requires them. Do not treat arbitrary names resolving to loopback as approved hosts.
Loopback callbacks default to enabled in Personal and disabled in enterprise profiles;
administrators can enable them for local agents. PKCE protects intercepted codes from
redemption by a listener without the verifier. The fact that login occurred does not
by itself protect against interception.

Reject unapproved schemes, userinfo, host suffix tricks, unexpected query/fragment
components, additional path segments, and ambiguous encoded-path variants. Do not use
a raw string prefix comparison for URL authorization. Administrators may add explicit
custom-scheme callbacks, such as the proposed Cursor callback
`cursor://anysphere.cursor-mcp/oauth/callback`, after verifying the client documentation.
Custom schemes are explicit registrations, not a general scheme wildcard.

### Provider verification record: 2026-11-03

- [OpenAI authentication documentation](https://developers.openai.com/plugins/build/auth)
  confirms both ChatGPT callback forms. The stable callback is supported when issuer
  identification requirements are met, and by older registrations. OpenAI instructs
  operators to use the exact production callback displayed in connector management.
- [Claude Code MCP documentation](https://code.claude.com/docs/en/mcp) documents random
  callback ports and `http://localhost:PORT/callback`. It also documents a version
  that used `127.0.0.1`, reinforcing the need for explicit supported host entries.
- The older official Anthropic article, “Building Custom Connectors via Remote MCP
  Servers,” appeared in search results with both Claude domains, but its URL returned
  404 on verification. Both web defaults remain proposed pending renewed official
  confirmation and real connector tests before shipping.
- The Cursor example is administrator configuration guidance, not a verified shipped
  default. Verify it against current Cursor documentation before enabling it.
- [RFC 8252](https://datatracker.ietf.org/doc/html/rfc8252) explains loopback redirects,
  variable ports and PKCE. It prefers loopback IP literals over the localhost name;
  explicit localhost support is needed for clients that use that documented callback.

## Personal approval authority

In Personal mode, Keycloak verifies authority to grant access. The configured
Windows service account determines file permissions. An authorized approver may
authorize a connection initiated by another person; matching the approver to a
Claude or ChatGPT account is not required. This supersedes the earlier forwarded-link
gate and any requirement to map the Personal login subject to a Windows user.

Retain fresh login for new connector authorization, browser correlation, exact
callbacks, PKCE and single-use codes. Citation login reuses the browser's Keycloak
session. No copied approval code or separate consent screen is required.

## Rejected or deferred options

| Option | Decision and reason |
| --- | --- |
| Exchange the chat client's own SSO login token | Rejected as the baseline: ordinary connector OAuth does not provide that login token; authenticate the connector through its supported OAuth flow. |
| Windows SSO token exchange as a separate required path | Deferred: organizational browser sign-in can reuse SSO, and the baseline must work across Windows and Mac. |
| End-user device pairing | Replaced by connector OAuth; avoid per-machine administrative approval and DHCP-dependent identity. Native-to-server pairing remains. |
| Separate local desktop identity mode | Merged into the deployment profiles; local transport must establish the same identity as remote transport. |
| Pasted connector and browser approval codes | Replaced by authenticated OAuth/browser sign-in; remove code-copying and reliance on access to an unauthenticated Console. |
| EMA / ID-JAG as an initial requirement | Deferred integration; ordinary connector OAuth is the baseline. Managed authorization may later improve central provisioning and policy enforcement. |
| Cloud-only Entra identity without an AD mapping | Outside the enterprise file-permission scope; deny with the explicit mapping error rather than substitute another identity. |

## Remaining implementation decisions

- Complete Keycloak federation configuration for each enterprise profile while
  retaining the consistent Keycloak administrator login.
- Complete enterprise registration mechanisms. Personal uses the installed Keycloak
  authority and Native's OAuth front end. An authorized approver may approve a
  connection initiated by another person; no chat-account binding is required.
- Define first-owner bootstrap, account recovery, and controlled rebinding of the
  Personal Windows identity. Recovery must not create an unauthenticated remote bypass.
- Set access/refresh/browser session lifetimes, revocation propagation, directory
  lookup credentials, SID-cache lifetime and invalidation behavior.
- Specify Native's internal identity assertion and current group-resolution behavior,
  including domain membership validation during enterprise setup.
- Verify which OAuth routes each cloud client must reach and which can remain internal.
- Design upgrade behavior for existing no-auth installations, Native OAuth grants,
  browser sessions and Windows bridges. Require explicit owner setup and reauthorization
  where needed; preserve installation pairing, data and unrelated configuration.
- Implement and validate local client OAuth/token storage on each supported OS. A common
  identity policy does not eliminate the local bridge's transport responsibilities.

## Acceptance scenarios

1. A Personal owner signs in from Windows or Mac and accesses documents only under the
   configured Windows identity. Another Keycloak user without the owner role is denied.
2. Enterprise users with different AD permissions receive appropriately different
   search, listing, text and original-file results. Administrative roles do not widen
   those permissions.
3. The same authenticated user obtains the same effective identity and permissions
   over local and remote connections, subject to current file state and access policy.
4. A citation opens after browser login and uses the profile's file identity:
   Native's service account in Personal, the mapped user in enterprise profiles.
   Subsequent links reuse the session. Shared links do not transfer the sender's access.
5. Missing AD mappings, directory failures, invalid tokens and revoked access fail
   explicitly. Unsynced Entra users see the specified message, not an empty search.
6. Client-facing tokens and citation URLs contain no SID. Clients cannot inject or
   override the effective SID. Native rejects unauthenticated internal identity claims.
7. Registration rejects callbacks outside the allowlist. Authorization rejects a
   callback differing from its registration. Code redemption rejects a changed callback,
   wrong PKCE verifier, expired code or reused code.
8. Test both Claude domains, both ChatGPT forms, and approved loopback variants with
   actual clients. Reject host suffix and encoded-path bypasses. Confirm enterprise
   loopback defaults remain disabled until explicitly enabled.
9. A person with Personal approval authority can authorize a connection initiated
   by another person. An account without that authority cannot grant access.
10. Development configuration cannot bypass login outside localhost; under the chosen
    strict default it cannot bypass login on localhost either. Verify through proxies
    as well as direct connections.
11. Token renewal, logout, user disablement and revocation behave according to the
    documented lifetimes and invalidate cached authorization as specified.
12. Enterprise setup verifies Native domain membership. Personal service-account
    changes cannot silently rebind the owner's file identity.
13. Upgrade and recovery preserve Native-to-server pairing and indexed data while
    requiring the new authentication setup before protected access resumes.

## Related documents

- [Current chat-client setup](../../configure/chat-clients/native-chat-setup.md)
- [Deployment and connection security](../../security/deployment-choices.md)
- [Current Windows MCP authentication](../../configure/chat-clients/windows-mcp-authentication.md)

## Implementation checkpoint

The current changes establish mandatory Console and gateway authentication, remove
the environment-controlled file-authorization bypass, and add administrator account creation during normal
server setup. Existing no-auth installations are returned to identity setup by
the database migration. Native pairing and indexed data are preserved.

Personal connector authorization and citation access now use the shared OIDC login
service with required-role validation. New connector authorization requires fresh
login; citations reuse the browser's Keycloak session. Native retains the configured
service-account file identity, independent of the approver. Copied-code approval is
retired. Windows local bridges use OAuth with DPAPI-protected refresh tokens.
Console sessions retain a 30-minute idle timeout and a 12-hour maximum.

An existing remote tunnel can serve the canonical Keycloak login address. Setup
coordinates this with deployment routing; host CLI recovery can restore the server
address. See [Personal authorization](../../configure/chat-clients/personal-sign-in.md) for migration,
session behavior, routing requirements and acceptance checks.

Enterprise profile provisioning and AD mapping, Mac packaging, and real-client
security acceptance remain outstanding. Automated checks do not replace testing
the complete browser flow through a deployed Cloudflare tunnel.
