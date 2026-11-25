# Connect chat clients to RokoRAG

Build only the Windows installer with `./server/build/build.ps1 -NativeOnly`
from the repository root to skip the server build. Both Native-only and full
builds publish framework-dependent Native binaries: the ZIP includes application
dependencies, but not the .NET runtime. Windows setup installs the machine-wide
x64 .NET 10 ASP.NET Core runtime if missing.

The adopted backup direction is nightly full physical backups with the WAL
needed for consistency, encrypted with age, exported through an optional bind
mount. The folder can be a final destination or staging for an external copy job;
the final destination must be on separate hardware. Restore is destructive
and in-place, followed by source reconciliation. Databasus is retired from
deployment. Backups are configured on the Console's **Backup exports** page; see
[backup exports](../../operate/backup-exports.md) and
[restore](../../operate/restore-backup.md).

Percona PostgreSQL 18.6 is the deployment image, with pgvector and `pg_tde`
available. Fresh databases are explicitly initialized with UTF-8 encoding;
setup must not inherit `SQL_ASCII` from the container's locale. Setup generates a
unique Percona keyring, stores it once in Native under the installation UUID,
and verifies retrieval before database initialization. PostgreSQL uses a protected
host `tmpfs,noswap` bind mount instead of a Docker key secret. Retries reuse the
same key. Native must be reachable after host reboot; an outage does not remove
a key already loaded into RAM.

Reset retains Native keys indefinitely and saves a non-secret recovery reference.
The prior fixed-key development database requires an explicitly confirmed reset
before fresh setup. Deployment never resets or converts existing data automatically.
See [TDE startup and key lifecycle](../../operate/backup-strategy.md#tde-startup-and-key-lifecycle).

Native's authenticated `EncryptionKey` API provides store-once, status and retrieval
using the saved application mTLS identity. Store-once accepts identical retries
and rejects replacement. `DatabaseTdeKeyring` is separate from SMB credentials;
`BackupRepositoryPassphrase` remains reserved and unused by the age backup design.

Personal connectors now use Keycloak sign-in instead of copied approval codes.
See [Personal connector and browser sign-in](personal-sign-in.md) for
the flow, upgrade requirements, tunnel paths and recovery. Keycloak verifies
authority to grant access; Native enforces the configured Windows service account's
file permissions. The approving person does not have to match the chat account.
Console sign-in is required; see [Administrator sign-in](../administrator-sign-in.md).

Start with the connection instructions for your chat client. For an existing
installation, you can create the tunnel and public route before completing
enterprise sign-in configuration. Configure the required identity details before
authorizing the chat client or testing document search.

- [Connect Claude to RokoRAG](#connect-claude-to-rokorag)
- [Connect Claude Desktop locally on Windows](claude-local.md), using the downloadable MCP extension without a tunnel
- [Connect ChatGPT Desktop locally on Windows](chatgpt-local.md), using the downloadable plugin without a tunnel
- [Connect ChatGPT to RokoRAG](#connect-chatgpt-to-rokorag)
- [Connect a client directly over HTTPS](direct-https.md), without a tunnel
- [Enterprise chat identity](#enterprise-chat-identity), for installations using organizational sign-in (SSO)

## Connect Claude to RokoRAG

Use the [Claude setup and repair guide](claude-remote.md) for the current wizard,
labels and troubleshooting. The release includes an offline copy. Claude's remote
route uses `mcp-claude:8025`; copy the Path filter from step 2 of the wizard.
Use **Manage connection** for settings and explicit revocation.

For a private Windows desktop connection, use [Claude local setup](claude-local.md).
Personal connectors and document browsers sign in through Keycloak; copied approval
codes are retired. Successful tunnel connectivity alone does not verify search or
document access. Test both before finishing setup.

## Connect ChatGPT to RokoRAG

For step-by-step instructions, open the [ChatGPT connector and management guide](chatgpt-remote.md).
ChatGPT now has its own guided Cloudflare tunnel connection. It uses a separate
Cloudflare hostname and route to `mcp:8025`; Claude uses `mcp-claude:8025`.
Upgrading removes old OpenAI tunnel connections. Create a new Cloudflare connection
for ChatGPT. Existing Claude connections are unaffected.

## Enterprise chat identity

ChatGPT and Claude share one installation-wide deployment setting,
`MCP_IDENTITY_MODE=native_single_user` or `entra`. The Console's **Chat clients →
Configure chat identity** form stores Entra connection details but cannot switch
the active mode. Keep `MCP_AUTH_MODE=native_single_user` as the transport gate and
`MCP_DOCUMENT_AUTHZ_STUB=false`. Native rejects chat deployments without an
explicit identity mode. Each connector keeps its own runtime and grants; repairing
one does not reset the other. Existing Claude Entra details are migrated into the
shared Native configuration automatically. Legacy Okta is supported only as an
explicit Claude-only deployment mode with OpenAI disabled.

Build and install Native and update RokoRAG together: the backend now sends the caller
token through `AuthorizeChatBatch`, rather than receiving and forwarding a SID.
Older Native/backend combinations are incompatible. Nothing automatically installs
these source changes into a running deployment.

The Docker query backend retrieves candidate search results from its index and sends
their source UUIDs and relative paths with the caller's token to Native. Native
resolves the SID, evaluates file read access, and returns per-candidate decisions;
it does not search the index or return result content. Docker excludes every
candidate without an explicit `ALLOW` decision before assembling the response to
Claude or ChatGPT. Missing or invalid decisions and authorization failures fail
closed. Neither the SID nor the Graph token is returned to Docker.

### Entra administrator setup

1. Register a single-tenant RokoRAG API application. Request v2 access tokens, expose
   delegated `rokorag.search` under `api://<API-client-ID>`, and grant delegated Graph
   `User.Read` with administrator consent. Create its confidential-client secret.
2. Register/configure separate OAuth clients for Claude and ChatGPT, grant each
   the RokoRAG delegated scope, and configure permitted users/groups. Claude uses
   `https://claude.ai/api/mcp/auth_callback`; copy ChatGPT's exact redirect URI
   from its connector management page. Follow your tenant's assignment and
   consent policies. Group-based application assignment may require additional licensing.
3. Run the coordinated Native and RokoRAG deployment update and select `entra` at
   the chat identity prompt. Enter keeps the current saved mode. A switch to
   `native_single_user` requires a separate confirmation explaining that all
   chat users will share one Windows identity for document trimming. The saved
   Entra details and protected credential remain available for a later return.
4. Enter the tenant UUID, RokoRAG API application UUID, and API client secret in
   RokoRAG's chat identity form. Keep the SID cache at 30 minutes unless your
   organization chooses another lifetime. In single-user mode the form is
   read-only and retains its prior values. Enterprise authorization remains
   unavailable until the Entra details are configured.
5. Configure each connector to use its registered OAuth client. Enter the
   ChatGPT client ID and secret as predefined OAuth credentials in ChatGPT's
   connector management; Entra is not offering dynamic client registration
   through RokoRAG. Both resource discovery endpoints advertise Entra. Each
   connector obtains its own RokoRAG API token. Initial connector sign-in may be
   necessary; a ChatGPT or Claude SSO session does not itself deliver a RokoRAG token.
6. Use AD-synchronized test users with different document permissions. Native
   exchanges the incoming API token through OBO and requests Graph
   `/v1.0/me?$select=id,onPremisesSecurityIdentifier`. Cloud-only users without an
   AD SID are denied. Do not add an SID claim to the client-facing tokens.

Native validates each connector's RokoRAG-audience token and uses the existing
OBO/Graph resolver and Windows file authorization. Automated tests cover the
configuration and simulated provider responses; live ChatGPT/Entra and
Claude/Entra acceptance, including token renewal, remains pending.

### Deferred Okta administrator setup

Okta is optional retained code; real-provider integration work is deferred. Entra
is the enterprise development path and does not require Okta.

1. Integrate AD with Okta and map each user's `objectSid` to an administrator-managed
   profile attribute, default `adSid`. Do not use a session `sid`, email address,
   or a user-editable attribute as the Windows identity.
2. Create an Okta OAuth service application for Native's directory lookup. Register
   an RSA public key and grant `okta.users.read` plus administrative permissions
   restricted to the relevant users. Retain the private key in PEM form for Native.
   The service credential permits identity lookup, not document access.
3. Configure the RokoRAG resource authorization server in Okta and allow the Claude
   client/users/groups through Cross App Access. The authorization-server audience
   is the exact RokoRAG public HTTPS origin; the resource is that origin plus `/mcp`.
   Grant `rokorag.search`. Match trailing slashes exactly to discovery.
4. Select **Okta managed authorization** in RokoRAG. Enter the Okta organization origin
   without a trailing slash, directory service client ID, signing key ID, mapped
   SID attribute, and managed connector client ID. Enter the RSA private key and
   the shared managed connector client secret. This implementation uses a
   pre-registered managed client with `client_secret_post`; its ID must match the
   signed ID-JAG `client_id`. Configure the same credential in the managed connector.
5. Enable managed authorization for RokoRAG in Claude and run its connection test.
   Native advertises the ID-JAG grant profile and accepts the JWT bearer grant at
   `/oauth/token`, issuing five-minute access tokens without SIDs. No per-user RokoRAG
   enrollment, approval codes, or refresh tokens are needed for this mode.

The supported local implementation uses one Okta organization and direct immutable
Okta user IDs in ID-JAG subjects. It does not infer account mappings from email or
automatically configure customer Okta/Claude integrations. Validate this exact
client authentication and subject configuration during the live pilot.

### Cache, revocation, and operation

Native keeps a bounded in-memory SID cache (200,000 entries) keyed by provider,
issuer/tenant, and immutable user ID. The default **30-minute absolute TTL** starts
after a successful lookup; hits do not extend it. Every request still requires a
valid credential and scope, and document authorization is evaluated separately.
Concurrent misses for an identity share one lookup. Cache entries disappear on
restart or configuration change. No stale SID is used after expiry if lookup fails.

Provider calls have an eight-second operation budget. Directory/JWKS GET requests
retry once on 429/503 only when the provider permits a delay of at most one second;
longer Retry-After values fail the request rather than retrying early. Token POSTs
are not automatically retried. The `RokoRAG.ChatIdentity` meter exposes SID cache hit
and miss counters without user identifiers.

Provider secrets remain in Windows Credential Manager. Blank secret fields retain
credentials for an identical configuration; re-enter secrets when changing binding
settings. Saving clears the cache and invalidates issued managed tokens. ID-JAG
replay protection persists across Native restarts. Disabling access at the identity
provider remains authoritative: existing valid tokens and cached identity mappings
can outlive an administrative change. The SID TTL is not a revocation guarantee.

**Revoke chat access** clears the enterprise cache and invalidates existing Okta
RokoRAG tokens, but an authorized client can obtain new ones. It cannot revoke an
Entra-issued access token. Remove provider authorization or disable the tunnel to
stop future access. Single-user revocation retains its existing behavior.

### Account-free development and live acceptance

`EnterpriseChatIdentityTests` supplies signed Entra/Okta tokens, JWKS, OBO token
responses, Graph profiles, and Okta profiles through an injected HTTP handler. No
tenant, network access, account, or installed emulator is needed. Production
endpoints and signature checks are not relaxed for these fixtures.

From the monorepo `win-native` directory, run:

```powershell
dotnet test tests/RokoRAG.Agent.Architecture.Tests/RokoRAG.Agent.Architecture.Tests.csproj --filter FullyQualifiedName~EnterpriseChatIdentityTests
```

Run the Python `tests.test_enterprise_identity`, `tests.test_chat_oauth`,
`tests.test_claude_chat`, `tests.test_search`, and `tests.test_search_trace` suites
with the configured project interpreter. Local fixtures establish provider protocol
behavior, not live Claude compatibility. Before rollout, test real provider consent,
managed client authentication, different employees' real AD/NTFS permissions,
expired credentials, provider revocation, and failures after cache expiry.

References: [Entra OBO](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-on-behalf-of-flow),
[Okta service applications](https://developer.okta.com/docs/guides/implement-oauth-for-okta-serviceapp/main/),
[MCP managed authorization](https://modelcontextprotocol.io/extensions/auth/enterprise-managed-authorization),
[Claude managed authorization](https://support.claude.com/en/articles/15537633-authorize-mcp-connectors-for-your-entire-organization).

Before indexing a large collection with a newly selected embedding model,
[test retrieval on a small representative collection](../models/embedding-models.md).
Both chat clients use the same model-aware retrieval and chunk preparation.

## Current implementation: Native OAuth single user

ChatGPT and Claude use separate named Cloudflare tunnels and public HTTPS origins.
Configure each in **Chat clients**. The tunnel credentials are held by Native;
OAuth registration and token exchange pass through RokoRAG's MCP service to Native.
Native validates PKCE and requires authorized Personal browser sign-in. See the
[ChatGPT guide](chatgpt-remote.md) and [Claude guide](claude-remote.md).

Upgrading deletes saved OpenAI Secure MCP Tunnel connection rows and their setup
progress. Their tunnel IDs and credentials cannot be converted to Cloudflare.
Create a new ChatGPT connection in **Chat clients**. Other Native credentials are
retained because they may be shared with other services.

Native's local OAuth listener uses `ROKORAG_CHAT_LOCAL_PORT` (default `7447`).
The public issuer and resource come from the finalized ChatGPT Cloudflare origin.
Old issuer, redirect, and OpenAI tunnel ID deployment settings are removed on update.

## Consent and revocation

`RokoRAG.Agent.Host.exe --chat-revoke` revokes the durable grant and current chat
sessions after local confirmation. Existing access tokens are rejected immediately.
## Authorized retrieval

### Required document authorization

Every installation checks document permissions through Native. The former
`MCP_DOCUMENT_AUTHZ_STUB=true` bypass is no longer supported. Existing configurations
must set it to `false` before deployment. Automated tests inject isolated test
implementations; deployment configuration cannot enable an allow-all policy.

In `native_single_user` mode the synthetic-folder restriction is removed.
Compatible indexed candidates across active folders are checked by Native before
RokoRAG returns excerpts, names or paths. Caller-supplied SIDs are rejected. Missing
tokens, failed validation, revocation or unavailable Native services deny access;
there is no fallback to development search.

The first version supports active **local NTFS sources using service-context
storage configuration**, and performs each search permission check while
impersonating the Windows account that approved access. In Personal mode that is
Native's configured service account, whoever is using the chat client. Windows must allow opening the file for read.
Native also hashes the current file and compares it to the indexed hash, withholding
stale content. Files over 512 MiB, SMB sources, credential-backed sources and paths
outside registered roots are withheld. Hashing adds disk work per candidate
document. The candidate scan is bounded and can return fewer results when many
candidates are denied. The paired controller is trusted to enforce Native's
decisions because RokoRAG holds plaintext chunks.

The unauthenticated `development` mode, fixed test SID and test-folder setting
have been removed. Every search requires authentication. The checked-in development
configuration enables MCP with Native document authorization.

API reference: [MCP tools and authorization](https://developers.openai.com/api/docs/guides/tools-connectors-mcp).

## Account-free development testing

See [enterprise identity architecture](../../develop/architecture.md#54-query-time-security-trimming-and-enterprise-identity) for real Entra acceptance testing. Authentication emulation has been removed.

## Connection-specific Personal sign-in

Local and Cloudflare connections use separate sign-in addresses and MCP grants.
A local client opens Keycloak through the configured server HTTPS address. Claude
or ChatGPT using Cloudflare opens Keycloak through that connection's tunnel.
Reconnecting from the chat client starts fresh login; it does not switch a shared
server address. In the remote setup wizard, **Check sign-in** verifies only that
connection. It does not restart the Console or change local access.

See [Personal connector and browser sign-in](personal-sign-in.md) for
upgrade behavior and diagnostic references. Native application pairing described in
`../../../win-native/docs/registration.md` is separate from these browser login transactions.

## Authorization batch limits

The gRPC file-authorization batch limit is 1,000; the local chat HTTP authorization
path caps a request at 100 files. These are separate interfaces, not interchangeable
search-result limits. See the search contract for its candidate and result budgets.
