# Security Implementation Architecture

Reviewed: 2026-11-11. This document describes the implemented security boundaries
and their known limitations. Code and deployment
configuration are the source of truth; this review is not a complete security audit
or verification of a running customer installation.

## System and trust boundaries

The supported topology is Windows Native plus one Linux Swarm host. The Docker
application is currently one trusted application, with shared authority among its
Native gateway consumers. Personal and enterprise user identities have separate
authentication and authorization requirements.

```mermaid
flowchart LR
    Users["Users / browsers / MCP clients"] --> Ingress["HTTPS ingress and application authentication"]
    IdP["Keycloak / configured identity provider"] --> Ingress
    subgraph Linux["Linux Swarm host"]
        Ingress --> App["Console / backend / MCP"]
        App --> Workers["Indexing and scan workers"]
        App --> DB["PostgreSQL / pgvector with TDE"]
        Workers --> DB
        App --> Gateway["Private Native gateway"]
        Workers --> Gateway
        Maintenance["Root-owned host maintenance"] --> RAM["Protected RAM keyring mount"]
        RAM --> DB
    end
    subgraph Windows["Windows Native host"]
        Native["Native service: API authorization and file access"] --> CM["Windows Credential Manager"]
        Native --> Files["Source files and Windows permissions"]
    end
    Gateway -->|"mTLS"| Native
    Maintenance -->|"Authenticated direct key provisioning"| Native
    App --> Providers["Optional external model / chat providers"]
    Workers --> Providers
```

Arrows are logical flows, not a complete network-port inventory or permission grant.
Application-to-gateway HTTP/gRPC uses the private Docker network; only the
gateway-to-Native hop is represented as mTLS. Not every application service joins
the Native network or accesses PostgreSQL: MCP calls the backend without direct
database access. Provider egress depends on configured processing and client paths.

## Native transport and shared application authority

Only `native-gateway` holds the application certificate/private key at runtime.
Root-owned host setup and maintenance retain the same identity. Runtime consumers
do not mount that private key. Envoy verifies Native using the saved trust root and
logical TLS name. The gateway publishes no host ports and has its own private,
non-attachable network; deployment checks network membership.

The generated gateway configuration allows specific storage and authorization
operations, provider credential `Store`, `Status`, and `Resolve`, and health methods.
Other routes, including pairing administration and encryption-key RPCs, are denied.
The generated configuration is the relevant deployment artifact; the base Envoy
template alone does not describe the deployed allowlist.

Trusted consumers are not independently authenticated to Native as separate
workloads. Network membership limits reachability, not each consumer's allowed
operations. A compromised trusted component can attempt provider-key retrieval or
replacement for a known binding. The gateway, host root, and Docker administrators
are stronger trust boundaries: possession of the application identity permits
direct access subject to Native's own checks. Runtime route exclusion is not a
separate cryptographic identity for host maintenance.

Evidence: [gateway provisioning](../../server/deployment/swarm/native_credentials.py),
[Native pairing](../operate/native-pairing.md), and
[provider credential contract](../reference/native-protocol/provider-credentials.md).

## Secret custody and delivery

Native stores provider keys in Windows Credential Manager under its service account.
The Console forwards entered secrets transiently and persists non-secret references
and endpoints. Provider bindings include purpose, UUID, and an endpoint hash;
callers cannot choose arbitrary Windows credential targets through this contract.
These identifiers are not authorization secrets. Endpoint binding constrains lookup,
not subsequent use of a returned raw key.

`Resolve` returns raw provider credentials to authorized application callers.
Native clears temporary buffers and credential leases, but this is not an end-to-end
secure-memory guarantee: callers and caches can retain copies. Credential target
names do not isolate processes using the same Windows identity. The provider RPC
contract currently has no key-deletion operation.

Not every application secret lives in Credential Manager. The pairing identity is
also held in root-owned Linux state and mounted into the gateway via Swarm secrets.
Other deployment secrets can be read from `/run/secrets` and expanded into process
environment variables by the secret entrypoint. Do not interpret Native custody as
a guarantee that no runtime process holds plaintext secrets.

Evidence: [Windows credential broker](../../win-native/src/RokoRAG.Agent.Credentials/WindowsCredentialBroker.cs),
[secret entrypoint](../../server/deployment/swarm/secret-entrypoint.go), and
[model-source lifecycle](../configure/models/model-sources.md).

## User and document authorization

Application pairing authenticates the application; it does not grant an end user
arbitrary source-file access. User tokens, consent, and Native file authorization
remain separate checks. MCP clients use their configured authentication flow;
browser citation sessions are separate from MCP grants. Citation URLs contain no
bearer tokens, and sharing a URL does not share the sender's authorization.

Personal browser access uses Keycloak sign-in and the supported Native approval
flow. Enterprise identity modes have their own configuration and acceptance needs.
Console administration requires authenticated administrator access and CSRF checks.
Native checks access before streaming source content. Full search/cache/revocation
coverage has not been independently verified by this review.

See [Personal authorization](../configure/chat-clients/personal-sign-in.md),
[source documents](../configure/chat-clients/document-links.md), and [deployment security](deployment-choices.md).

## Database encryption and key lifecycle

Setup creates an installation-specific Percona keyring and stores it in Native.
Application databases share its principal key. Root-owned host provisioning retrieves
the keyring into a verified `tmpfs,noswap,nodev,nosuid,noexec` mount. The directory is
mode 0700 and the keyring mode 0600, owned by PostgreSQL's pinned image UID/GID.
PostgreSQL mounts the keyring directory writable because the file provider requires
write access. This prevents an ordinary disk-backed key-file fallback; it does not
protect keys from a compromised host administrator or PostgreSQL process.

Startup refuses to proceed without the key and rejects unsupported existing database
state rather than silently replacing keys or resetting data. Initialization enables
WAL encryption, `tde_heap` defaults, and encryption enforcement. The `postgres`
database explicitly uses plain heap; do not claim every database object or storage
artifact is encrypted. TDE is not a substitute for database privileges, transport
security, source permissions, or protection against authorized query access.

Keys currently have no automatic rotation, expiry, retirement, or deletion. Reset
retains Native keys and a non-secret recovery reference. Database availability after
reboot depends on successful key delivery from Native. The encryption-key RPC
service supports store-once, status, and resolution; its existence does not make it
available through the runtime gateway.

Evidence: [TDE initialization](../../server/deployment/swarm/postgres-init-tde.sh),
[startup guard](../../server/deployment/swarm/postgres-start.sh),
[encryption-key service](../../win-native/src/RokoRAG.Agent.Transport/EncryptionKeyGrpcService.cs),
and [key delivery and recovery details](../records/decisions/backup-design.md).

## Recovery status and external data flows

The selected replacement backup design is encrypted, self-contained full physical
backups with the required WAL and matching TDE keyring encrypted inside each new
package. Scheduling, export/status, retention, and in-place database restore are
implemented. Windows exports with the encrypted application credential extension also support recovery through Setup on a replacement PC. The new PC establishes its own Native pairing. The customer
retains the age private identity separately. See [Backups](../operate/backup-exports.md).
Databasus is retired.
Compatibility tests are evidence of a tested backup mechanism, not complete host-loss
recovery. Source files remain authoritative, but application and identity state also
need protection; rebuilding embeddings does not recover all configuration.

On-premises installation does not guarantee on-premises processing. External model
APIs and cloud chat clients may receive document content. A private MCP bridge reduces
inbound exposure but does not keep retrieved text away from a cloud model. Review
configured providers, tunnels, telemetry, logs, model downloads, and backup destinations
when assessing outbound data. See [deployment-choices.md](deployment-choices.md).

## Proposed evolution and verification limits

Native credential RPCs, pairing, certificate lifecycle, identity administration,
and application-level access denials now have a dedicated Windows Event Log audit
channel. Sensitive operations require confirmed recording, with an explicit
revocation exception. Windows owns persistence and retention; there is no additional
application audit database. Linux/application-wide audit coverage remains future
work. See [Audit event reference](../reference/audit-events.md) for the event catalog and failure semantics.

The proposed design separates runtime, administration, and host key maintenance,
with automatic identity lifecycle management and narrower workload privileges.
It also adds verified disaster recovery and backup-aware key retirement/rotation.
These controls are not implemented by this documentation change.

Further review must verify deployed database grants, authorization across search and
caches, all secret consumers, update integrity, audit-event coverage, and supported
identity-mode behavior. Customer IT owns host access, backup destinations and recovery
kit custody, and deployment of supported updates; product tooling should make these
responsibilities explicit and testable.
