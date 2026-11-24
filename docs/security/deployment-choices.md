# Security considerations for deployment and client connections

See [Security Implementation Architecture](security-architecture.md) for the
application's current security boundaries, implemented controls, and known limitations.

This document records the security differences between RokoRAG deployment approaches,
their current protections, and decisions still under discussion. It is intended for
operators, deployment designers, and AI assistants helping them. It is not a claim
that every configuration has been independently security-tested.

[Personal sign-in](../configure/chat-clients/personal-sign-in.md) describes current connector and
browser authentication. The [identity proposal](../records/decisions/identity-authorization-proposal.md)
is historical design context; no-auth and copied approval codes are retired.


**Similar disclosure of document content to an AI provider does not mean an equivalent
threat profile.** Where data is processed and who can initiate requests to RokoRAG
are separate decisions. A local MCP connection can reduce external exposure even
when the user chooses a cloud AI provider.

## Application-to-Native boundary

The Docker application is one trusted application, paired to Native through a
single gateway. Private network membership limits direct gateway access; attached
services do not have independently enforced Native credential permissions.
Compromise of a trusted component can expose application-level authority,
including provider-key resolution for known bindings. User-token and file-access
checks remain separate requirements for document operations.

See [Native pairing](../operate/native-pairing.md) for credential custody, endpoint binding,
TLS, the consequences of a compromised component, and recovery. This shared
boundary is intentional; per-service segregation is not a current guarantee.

## Compare the approaches

| Approach | Document processing and disclosure | Who can reach RokoRAG? | Additional components to trust |
| --- | --- | --- | --- |
| Cloud AI through a published Cloudflare Tunnel | Retrieved content goes to the cloud AI provider; Cloudflare also participates in the request and response path. Parsing and embedding locations are separate configuration choices. | External callers can reach published routes, subject to configured edge restrictions and RokoRAG authorization. | Cloud provider, Cloudflare, tunnel configuration and credentials, and the exposed application handlers. |
| Cloud AI through a local MCP bridge | Retrieved content still goes to the cloud AI provider. The bridge-to-RokoRAG connection can stay on the private network. | RokoRAG can be restricted to private-network clients; this assumes no parallel public route is enabled. | Cloud provider, workstation, bridge executable and dependencies, local token storage and update process. |
| Local parsing, embeddings and LLM inference | Document processing can stay on-premises if all processing services and data flows are configured accordingly. | Determined by local network and ingress configuration; local inference alone does not restrict server reachability. | Local infrastructure, client software, model-serving software and their dependencies. |

The following diagrams show logical request paths; responses travel back along those
paths. They do not imply that all transport connections originate in the same direction.

### Cloud AI through Cloudflare Tunnel

```text
Cloud AI service -> Cloudflare published hostname -> tunnel -> RokoRAG
Reader's browser -> Cloudflare published hostname -> tunnel -> document routes
```

`cloudflared` establishes outbound transport connections, avoiding the need to open
an inbound origin port. Those connections nevertheless carry externally initiated
application requests into RokoRAG. A published application therefore has an external
attack surface even though its origin has no directly exposed inbound port.
[Cloudflare Tunnel documentation](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/).

For this deployment, the published MCP, OAuth and document handlers must withstand
unauthorized requests, probing, authentication attacks and application vulnerabilities.
Authentication and path restrictions reduce exposure; they do not remove it. Keep
publication limited to the required routes. Do not publish the Console or general
`/api/` routes through the chat tunnel. The exact citation route filter is in the
[source-document guide](../configure/chat-clients/document-links.md).

Claude's standard remote custom connector originates requests from Anthropic's
cloud, including when used from Claude Desktop. Installing Desktop does not make
that connector's requests local. Specialized deployments and other clients require
separate verification; do not assume their network behavior from their product name.
[Claude remote connector network requirements](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp).

### Cloud AI through a local MCP bridge

```text
Desktop client -> local bridge -> private HTTPS endpoint -> RokoRAG
Desktop client -> cloud AI provider (including retrieved content)
Reader's browser -> private HTTPS document endpoint -> RokoRAG
```

This is private connectivity, not entirely on-premises processing. It avoids needing
an Internet-reachable RokoRAG endpoint for that client and removes Cloudflare from
this path. That reduction in external attack surface remains valuable even though
the cloud model receives retrieved content. Existing public tunnels must be assessed
separately: adding a private connection does not disable them.

The tradeoff is software and credentials on each workstation. Verified HTTPS protects
transport but does not prevent a user or attacker from modifying a writable bridge
executable or configuration. Enterprise deployment should assess protected installation
paths, controlled updates, application execution policies and token storage. A `.mcpb`
package alone does not establish sandboxing or tamper resistance.

RokoRAG must enforce permissions independently of client behavior. A modified bridge
cannot legitimately choose a different identity by changing a username, but it could
misuse or disclose tokens and documents available to its authenticated user.

**Implementation status:** the Windows Go bridge is shipped in Console-generated
bundles and uses browser OAuth for Personal sign-in. Packaging does not itself
establish enterprise approval or workstation tamper protection. See
[Direct HTTPS setup](../configure/chat-clients/direct-https.md) for setup and acceptance checks.


### Local processing and inference

```text
Local sources -> local parsing -> local embeddings and storage
Local client -> local retrieval -> local LLM -> local client
```

Reserve "document data stays on-premises" for a configuration that actually keeps
parsing, embeddings, storage, retrieval and inference there. Verify outbound data
flows, including external model APIs, processing fallbacks, logs, telemetry and
backups. A local MCP bridge or a local LLM alone is insufficient. Network access
controls, authentication, patching and document permissions still matter on-premises.

## Identity, tokens and authorization

SSO establishes the user's identity. The MCP client presents access tokens on requests;
RokoRAG validates them and enforces permissions using the authenticated identity.
The client does not determine identity through an independently trusted username or
workstation address. The issuer and renewal flow depend on the configured identity
provider; SSO does not remove client-side token handling.

With a local bridge, that bridge acts as the OAuth client and must handle any tokens
it receives, even though the organizational identity provider handles passwords and
MFA. With a cloud-managed remote connector, the provider handles the connector's
client-side credentials. Token protection matters in both cases: possession of a
usable bearer token can allow impersonation within its permissions until expiry or
effective revocation.

Single Windows user mode binds approved access to the configured Windows identity.
Console sign-in is required; no-auth mode is unsupported. "One user" does not mean that
every browser or network caller should have access.

## Current citation and browser protections

Document link settings identify documents and contain no access token. Sharing a URL does not
share the sender's authorization. Browser access is independent of the MCP client's
connection: connecting Claude does not authorize the browser that opens a citation.

In Personal mode, a browser without a session is redirected to Keycloak sign-in.
An authorized Personal approver grants access under Native's configured service
account. No approval code is copied into Console. Document reads still require
Native authorization.


The browser receives a Secure, HttpOnly, SameSite=Lax session cookie. Approved sessions
last up to seven days and can survive server restarts. Approval is for browser access
under that identity, not just the initial citation. In Entra mode, readers instead
use their organizational sign-in. See the [browser access instructions](../configure/chat-clients/document-links.md).

**Do not approve a public or shared computer or browser profile.** Another person
using the authorized profile could open documents with your access. Closing the tab
or browser does not sign you out. At the document origin, open `/documents/session`
and click **Sign out** to end that browser's access. Use **Document link settings -> Manage
browser sessions -> Revoke all browser access** if an untrusted browser was approved.
These actions do not disconnect Claude and cannot remove files already downloaded.

Console administration requires authenticated administrator access and CSRF checks.
Do not publish the administrative Console to provide document sign-in; remote
connectors have their own restricted login routes.

## Open decisions

Refresh tokens rotate but have no time-based expiry; explicit revocation is the
current boundary. Changing that policy, browser-session duration, enterprise
workstation protection or identity-mode acceptance requires separate evidence and
a deliberate decision.


External documentation reviewed on 2026-10-27. Recheck client behavior when versions
or deployment modes change; do not assume identical capabilities for Claude, OpenAI
or other providers.
