# Architecture

See [Security Implementation Architecture](../security/security-architecture.md) for current
trust boundaries, secret custody, authorization, and encryption/recovery limitations.


This document is part of the customer deliverable set. It begins with an adoption-oriented overview of the system and its incorporated third-party software, then records the detailed architecture and operating boundaries for the file indexing system.

Reviewed against the RabbitMQ implementation on 2026-09-14. Older Temporal
validation reports are historical evidence, not the current deployment design.
The MCP architecture and Claude setup below were reviewed against the implementation
on 2026-10-01; live Claude pairing remains an installation-specific acceptance check.

## Architecture overview

Embedding inputs follow a versioned, model-aware preparation policy shared by
indexing and search. Publisher metadata supplies tokenizer limits and prompts;
verified adapters handle missing conventions. Every parser feeds token-aware
chunking before embedding. See [embedding model preparation and rollout](../configure/models/embedding-models.md)
for compatibility, the read-only audit, and the recommended small-collection test.

RokoRAG is a single-host application for discovering files, parsing supported formats, generating embeddings, and maintaining a PostgreSQL/pgvector index. Development deployment now uses single-node Docker Swarm through the [saved-configuration deploy workflow](../../server/deployment/swarm/README.md); existing Compose assets remain a legacy reference. RabbitMQ provides durable scan and filename queues. A single file runner executes parsing, embedding, and persistence for each accepted file task. Manual and scheduled Sync scans are active; automatic Native Agent event ingestion remains future work. The administration console manages watched folders and model configuration and links the independently hosted operational interfaces through a shared Traefik navigation and authentication boundary.

The supported production baseline is one recoverable node rather than a highly available cluster. Source files remain canonical; production requires backups of durable application and identity state, and the index can be reconciled or rebuilt after restoration. Third-party containers are identified by version and digest in deployment configuration and are pulled from their publishers; they are not relicensed as part of RokoRAG.

The product name is written **RokoRAG** in user-facing text. Machine-readable identifiers use the punctuation-free lowercase slug `rokorag`; environment-variable prefixes use `ROKORAG_`.

Changes that form one logical unit across repositories carry the same short correlation token in every commit. The token format is `ROKORAG-<area>-<sequence>` and each commit records it as a `Cross-Repo-Change:` trailer; for example, the initial Native Agent boundary proof uses `ROKORAG-NA-001`. This token is traceability metadata only. It is not a release version, workload identity, credential, or authorization input.

The monorepo migration is complete (section 17). Cross-repository trailers are
historical; one commit now identifies changes to both applications.

## MCP connection decision

MCP runs as a separate service and calls the backend API without database access.
Claude remote, ChatGPT remote and Direct HTTPS share authorized retrieval behavior
but retain distinct origins, tokens and grants. Saved Chat clients configuration
owns connection state. Claude routes to `mcp-claude:8025`, ChatGPT to `mcp:8025`;
Direct HTTPS uses the server ingress. No Native gateway port is published.

Personal connectors use Keycloak browser sign-in; enterprise identity has separate
provider configuration and acceptance requirements. The local Go bridge is shipped
and uses browser OAuth in Personal mode. Neither cloud-provider login nor application
pairing substitutes for document authorization.

Use [chat setup](../configure/chat-clients/native-chat-setup.md), [Direct HTTPS](../configure/chat-clients/direct-https.md), and
[Personal authorization](../configure/chat-clients/personal-sign-in.md) for current steps and
connection-origin rules. Copy Cloudflare's route filter from the wizard.

## Source-document access and citations

Search and document tools return an optional original-document link. Browser
sessions are separate from MCP grants and require sign-in at the document origin.
Native checks access before streaming source content. Citation URLs contain no
bearer tokens; sharing a URL does not share authorization. Use
[source documents](../configure/chat-clients/document-links.md) for session management, supported file types
and delivery limitations. Use [Search API](../reference/search-api.md) for tool schemas.

## Deployment versus runtime configuration

The following matrix separates implemented runtime controls from planned changes. Deployment owns installation, infrastructure, service topology, and
startup-dependent configuration. Runtime administration owns application choices
that can be applied safely to new requests or jobs. Moving a control into the
Console does not make its underlying operation restart-free.

| Configuration | Current behavior | Recommended owner | When changes take effect |
|---|---|---|---|
| Provider API keys | Entered or replaced in the Console and forwarded to Native storage; only the opaque reference is persisted. Bifrost resolves keys through the shared Native application gateway. | Runtime administration and Native App secret custody. | New requests after Native confirms the save; in-flight requests may finish with the previous key. No service restart. A bad replacement requires replacement again; use Test connection to verify provider access. |
| Model selection and provider settings | RokoRAG sources own provider endpoints and credential references; every Bifrost deployment references a source. | Runtime administration. | Source edits affect new requests. A changed credential destination requires key entry in the Console. Model edits are usable after Bifrost application succeeds; pending/failed deployments reject calls. Changing embedding space requires re-indexing. |
| Watched folders and schedules | Already managed through the Console and backend. | Runtime administration. | Future scans follow updated settings. Saving a schedule does not start a scan. |
| Global scan exclusions and retry settings | Distributed as deployment configuration; some consumers cache it at startup. | Runtime candidate (planned). | Currently after affected services update/restart. Target: take a validated snapshot at the start of each scan; active scans retain their settings. |
| OCR and document-processing options | Distributed through deployment configuration; some initialize parser engines. | Split by setting. | Target: request-level options apply to new jobs. Engine initialization changes remain deployment-managed and require affected service restarts. |
| Parsing and embedding concurrency | Determines worker counts and service replicas. | Deployment. | After affected services are updated/restarted. |
| Pipeline queue count | Determines queue topology and worker assignment. | Deployment. | After a coordinated worker update. |
| GPU assignments and memory limits | Applied to containers by deployment. | Deployment. | After affected containers are replaced. |
| MCP service installation and provider enablement | Master MCP switch plus independent OpenAI and Claude switches determine service instances and Native OAuth configuration. | Deployment. | After deployment update; existing OpenAI identity is retained when adding Claude. |
| Claude origin and OAuth listener ports | Deployment supplies the public HTTPS origin and separate Native loopback listener ports. | Deployment. | After coordinated configuration/update; console origin must match deployment. |
| Chat approval and revocation | Native binds separate OpenAI and Claude grants to one Windows owner; console selects the provider or revokes all. | Runtime administration; Native owns authorization. | Approval enables the intended grant; revocation denies subsequent access and refresh without restarting the other provider. |
| Tunnel ID, credential selection and enabled state | OpenAI and Claude connections are managed in Administration → Chat clients. | Runtime. | Manager reconciles about every five seconds and reconnects affected tunnels; RokoRAG and indexing do not restart. |
| Direct HTTPS routing, certificates, and published ports | Proxy and infrastructure configuration. | Deployment. | After proxy configuration reload or service update, depending on the change. |
| Images, dependencies, and debugger settings | Build/startup configuration. | Deployment. | After rebuild or service replacement. |
| Database names, volumes, and storage locations | Define infrastructure identity and persistent storage. | Deployment/recovery tooling. | During an explicit migration or recovery operation, not an ordinary settings update. |
| Native App pairing and initial identity bootstrap | Establish deployment trust and initial access. | Installation/recovery tooling. | During initial setup or explicit repair. |

Provider credential, model-source, and tunnel lifecycle management are implemented.
Per-job settings remain a runtime candidate. The Console should report whether a
change is active, pending the next request/job, or requires a reconnect/restart.
Deployment updates must not overwrite settings once runtime administration owns
them. Other planned controls remain explicitly marked in the matrix.

## Model sources and chat integrations

Every Bifrost model deployment references a named RokoRAG source. PostgreSQL owns
non-secret source and deployment records; Bifrost receives applied routing
configuration. The Native App stores endpoint-bound provider keys in Windows
Credential Manager. FastEmbed retains its separate local configuration.

| Configuration | Contains | Used by |
|---|---|---|
| Model source | Name, configured provider type from the provider catalog, endpoint, optional API version, and opaque Native credential reference. | Bifrost request adapter. |
| Model deployment | Source reference, provider model identifier, active state, and application status. Capabilities are reported by Bifrost. | RokoRAG model selection and routing. |
| Chat integration | ChatGPT, Claude, or local chat application; MCP connection method, authentication configuration, and connection status. | MCP clients and connection infrastructure. |

The diagram shows the implemented OpenAI and Claude connection paths; dashed local
chat paths remain proposals. The local chat host remains to be selected. A RokoRAG-hosted chat experience is a
possible future consumer, not an existing feature.

```mermaid
flowchart LR
    subgraph Sources["Model sources and associated deployments"]
        OpenAI["OpenAI - Research account"] --> Embedding["Embedding model deployment"]
        Anthropic["Anthropic - Research account"] --> ClaudeModel["Claude model deployment"]
        LocalSource["Local inference server"] --> LocalModel["Local chat model deployment"]
    end
    subgraph Clients["Chat integrations"]
        ChatGPT["ChatGPT application"] --> Tunnel["Cloudflare Tunnel"]
        ClaudeChat["Claude chat application"] --> ClaudeConnection["Cloudflare Tunnel"]
        LocalChat["Local chat application - planned"] -.-> Internal["Internal MCP address - planned"]
    end
    Tunnel --> MCP["OpenAI MCP instance"]
    ClaudeConnection --> ClaudeMCP["Claude MCP instance"]
    Internal -.-> MCP
    MCP --> Search["RokoRAG search API"]
    ClaudeMCP --> Search
    Search --> Native["Native: provider token validation and Windows document permissions"]
    Search --> Routing["Configured embedding route"]
    Routing --> Embedding
    LocalChat -. "selects an answering model" .-> LocalModel
```

Bifrost routes model calls; MCP exposes retrieval tools. ChatGPT and Claude's own
chat applications select their answering models independently of RokoRAG's model
catalog. RokoRAG controls the embedding model used for retrieval. A future RokoRAG-hosted
chat experience would also select an answering model from the configured sources.
Model association alone does not enable a model as an MCP client; a chat host must
discover tools, execute calls, and provide their results to its answering model.

The Native App owns provider secret values while runtime
administration manages credential references, usage, status, and replacement.
Models sharing a credential and endpoint binding use its replacement on subsequent requests. Reusing
that credential for a model does not grant MCP access. MCP uses separate Cloudflare
tunnel credentials and user OAuth authorization. See [runtime model configuration](../configure/models/model-sources.md)
for model credentials.

## Third-party component matrix

This matrix is the human-readable adoption inventory. It describes direct components and important licensing or operational boundaries, but it is not a substitute for the release-specific SBOM or the authoritative license texts. A digest is authoritative when an image tag and its immutable digest differ.

### Container and platform components

| Component | Role | Version / artifact | Required | License / edition | Delivery and adoption notes |
|---|---|---|---|---|---|
| Python | Runtime for RokoRAG-owned services | 3.13 slim; digest-pinned base image | Yes | PSF License; base OS packages retain their licenses | RokoRAG images are built from the pinned upstream image. Final-image SBOMs must include Python and Debian or Alpine packages. |
| Traefik Proxy | Browser gateway, routing, TLS termination, and shared navigation middleware | 3.7.11; digest-pinned | Yes | MIT, Community | Pulled from the upstream registry. The Community edition has no native OIDC middleware; protected routes use OAuth2 Proxy where native application OIDC is unavailable. |
| Rewrite Body plugin | Injects the static navigation toolbar into HTML responses | 1.2.0 | Yes for the shared toolbar | Apache-2.0 | Downloaded by Traefik from `github.com/packruler/rewrite-body`; API and non-HTML responses bypass it. |
| PostgreSQL and pgvector | Application, identity, and model-management persistence plus vector storage | Percona PostgreSQL 18.6 with pgvector; digest-pinned | Yes | PostgreSQL License | Pulled as the upstream `percona/percona-distribution-postgresql` image. TDE is available but encryption is not enabled. HNSW acceleration with exact fallback is implemented. |
| Databasus | Scheduled PostgreSQL physical backup, WAL capture, retention and encryption | 3.67.2; digest-pinned | Required in every deployment | Apache-2.0 | Managed storage choices are S3-compatible storage or an administrator-secured network mount. Direct SFTP is excluded because the pinned transport ignores host-key verification. See [Backups](../operate/backup-strategy.md) for readiness checks and outstanding host-loss recovery work. |
| Keycloak | OIDC issuer, local identity store, and enterprise identity broker | 26.7.2; digest-pinned base image | Yes in authenticated deployments | Apache-2.0 | RokoRAG builds an optimized runtime from the upstream image. The supported topology is a single node with backup and recovery. |
| OAuth2 Proxy | Shared OIDC browser session and Traefik `ForwardAuth` boundary | 7.15.3; digest-pinned | Required for protected services without usable native OIDC | MIT | Two service-specific instances currently protect the shared gateway and SigNoz authorization boundary. |
| Envoy Proxy | Shared application gateway to Native over mutual TLS | 1.39.1; digest-pinned | Required for application access to Native | Apache-2.0 | Uses one paired application identity and a generated operation allowlist. No per-service identities. |
| RabbitMQ | Durable scan and filename queues; queue metrics | See deployment image configuration | Yes | MPL-2.0 | Persistent quorum file queues, publisher confirms, manual acknowledgements, and single-active-consumer ordering. One node requires backup/recovery; it is not HA. |
| Bifrost model gateway | Cloud model and embedding routing | v2.3.2; digest-pinned | Optional with local-only embeddings | Apache-2.0; bundled notices apply | RokoRAG copies the upstream binary into its adapter image. Dashboard is not published; see deployment/bifrost/README.md. |
| FastEmbed | Local embedding inference and model catalog | Python package 0.8.0 in a RokoRAG-owned service | Optional | Apache-2.0; downloaded models retain their own licenses | Model weights are stored in a protected external volume. Only models approved for the deployment's intended use may be installed. |
| Docling Serve | Parsing and structural chunking for PDF, DOCX, and PPTX | Digest-pinned upstream base image; release tag not recorded | Required for those formats | MIT for the software; model/data artifacts retain their own terms | RokoRAG adds chunk conversion, admission limits, logging and CPU/GPU/OCR configuration. Record a human-readable upstream version as well as the digest before release. |
| dbmate | SQL-first database migration runner | Digest-pinned upstream binary | Required during migration | MIT | Copied from the upstream image into a small RokoRAG migration image. Record the human-readable upstream version before release. |
| SigNoz | Operational logs, traces, metrics, and query UI | 0.138.0; digest-pinned | Operationally optional | Hybrid: MIT outside `ee/` and `cmd/enterprise/`; separately licensed enterprise content | Pulled from upstream rather than redistributed by RokoRAG. The reference configuration uses the community path with gateway authorization and supported impersonation, not native enterprise SSO. |
| SigNoz OpenTelemetry Collector | Docker log ingestion and OpenTelemetry normalization | Digest-pinned `latest` artifact | Required when SigNoz is enabled | Apache-2.0 | Replace the floating human-readable tag with a release version while retaining the digest. |
| ClickHouse Server | SigNoz telemetry storage | 25.12.5; digest-pinned | Required when SigNoz is enabled | Apache-2.0 | ClickHouse data and Keeper coordination state form one recovery unit. |
| ClickHouse Keeper | SigNoz storage coordination | 25.12.5; digest-pinned | Required when SigNoz is enabled | Apache-2.0 | Single-node baseline; restore consistently with ClickHouse rather than treating it as disposable state. |

### Direct Python dependencies

Versions below come from the tracked `uv.lock`. Transitive dependencies remain part of the release image and must appear in its generated SBOM.

| Package | Role | Locked version | Scope | License | Adoption notes |
|---|---|---:|---|---|---|
| FastAPI | Application and Console HTTP framework | 0.139.0 | Runtime | MIT | Permissive dependency. |
| Jinja2 | Server-rendered Console templates | 3.1.6 | Runtime | BSD-3-Clause | Permissive dependency. |
| python-multipart | Form and multipart request parsing | 0.0.32 | Runtime | Apache-2.0 | Permissive dependency. |
| psycopg and psycopg-binary | PostgreSQL client and packaged native implementation | 3.3.4 | Runtime | LGPL-3.0-only | Remains LGPL rather than Apache-licensed. Redistribution of a built RokoRAG image must satisfy the applicable LGPL and bundled-native-library obligations. |
| aio-pika | Asynchronous RabbitMQ client | See uv.lock | Runtime | Apache-2.0 | Confirmed publication and explicit delivery acknowledgements. |
| Uvicorn | ASGI server | 0.51.0 | Runtime | BSD-3-Clause | Permissive dependency. |
| PyJWT | OIDC/JWT processing with cryptographic support | 2.13.0 | Runtime | MIT | Cryptography and its native transitive dependencies must remain in the SBOM. |
| FastEmbed | Local embedding implementation and supported-model catalog | 0.8.0 | Optional runtime | Apache-2.0 | Package licensing does not govern downloaded model weights. |
| Coverage.py | Coverage measurement | 7.15.4 | Test only | Apache-2.0 | Not included in production dependency groups. |
| python-docx | DOCX acceptance-fixture generation | 1.2.0 | End-to-end test only | MIT | Not required at application runtime. |
| python-pptx | PPTX acceptance-fixture generation | 1.0.2 | End-to-end test only | MIT | Not required at application runtime. |
| ReportLab | PDF acceptance-fixture generation | 4.5.1 | End-to-end test only | BSD-3-Clause | Not required at application runtime. |

`certifi` 2026.6.17 is a transitive MPL-2.0 dependency, and `tqdm` 4.69.0 carries its upstream MIT/MPL terms. They may coexist with the GPL-3.0-only RokoRAG work, but their original licenses and notices remain applicable in distributed application images.

### Browser assets

| Component | Role | Version / source | License | Delivery and adoption notes |
|---|---|---|---|---|
| HTMX | Console interactions | 2.0.4 from unpkg | 0BSD | Versioned but currently loaded from a public CDN. Vendor it for an offline, reproducible release. |
| Tailwind CSS | Console styling | 3.4.17, pinned in console/package-lock.json | MIT | Compiled by both Console Dockerfiles and served locally. No browser compiler. |
| ECharts | Planned application dashboard charts | Not currently loaded | Apache-2.0 | Architectural selection only; add an exact version and delivery record when implemented. |

### Model artifacts

Software licenses do not automatically cover model weights. Every locally downloaded or externally configured model requires an independent approval record.

| Model or source | Use | License status | Adoption notes |
|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | Verified local embedding model | MIT; model card permits commercial use | Approved current example. Pin the model revision in release records so an index can be reproduced. |
| `jinaai/jina-embeddings-v3` | Model exposed by the FastEmbed supported catalog | CC-BY-NC-4.0 | Not approved for unrestricted commercial deployment. The Console must not treat presence in the upstream catalog as license approval. |
| Docling model artifacts | Layout and document processing | Artifact-specific; commonly CDLA-Permissive-2.0 or Apache-2.0 | Record the exact artifacts and licenses downloaded by the pinned Docling image. |
| Bifrost provider models | Externally hosted embedding or language models | Provider- and model-specific | Administrators must verify provider terms, regional availability, data handling, and commercial entitlement independently of Bifrost's software license. |

The authoritative release controls, unresolved entitlement questions, and artifact-generation steps are maintained in [compliance.md](../release/compliance.md).

## Current architecture diagram

```mermaid
flowchart TD
    UI[Console: folders, indexing, schedules, models] --> API[RokoRAG API]
    API --> ScanQ[RabbitMQ scan queue]
    Scheduler[Scheduled Sync in scan worker] --> ScanQ
    ScanQ --> Scan[Scan worker]
    Scan --> Native[Authenticated Native Agent: traversal and file reads]
    Scan --> FileQ[RabbitMQ filename queues: canonical-path hash]
    Scan --> DB[(PostgreSQL / pgvector)]
    FileQ --> Runner[Indexing runners: one unacknowledged task per queue]
    Runner --> Native
    Runner --> Docling[Docling parsing / OCR]
    Runner --> Embed[FastEmbed or Bifrost embeddings]
    Runner --> DB
    UI --> Metrics[RabbitMQ metrics and job progress]
```

The runner sequences stages directly; there is no workflow per file or tile,
intermediate broker queue, or PostgreSQL execution scheduler. Parser and embedding
services scale independently. The Native Agent does not receive broker credentials.
Traefik/Keycloak protect browser access; the paired Envoy gateway authenticates the application to Native.
SigNoz receives operational logs and telemetry.

## 1) Deployment model

- Single-host deployment for v1.
- Use `scripts/deploy.py` and the saved single-node Swarm configuration to build/update the application stack.
- Revisit Kubernetes only if the deployment needs to become multi-host.

## 2) Runtime and service boundaries

- Python runtime: 3.13
- Backend framework: FastAPI
- The administration console is a separate FastAPI service using Jinja2 templates, HTMX interactions, and Tailwind styling.
- The Native Windows service owns authenticated host filesystem access, source state and secret custody.
- The Docker application owns indexing policy; scripts/deploy.py manages the Swarm deployment.

## 3) Core application stack

- UI dashboard: Console navigation and indexing statistics; ECharts remains planned for historical charts.
- Operational visibility: SigNoz UI in Docker.
- Document processing: Docling.
- Durable task delivery: RabbitMQ; job progress and result receipts: PostgreSQL.
- Database: PostgreSQL with pgVector.
- Database access: psycopg with `psycopg.sql`.

## 4) Persistence and secrets

- PostgreSQL runs in Docker with a named Docker volume for persistence.
- The PostgreSQL image defaults are intentionally conservative and are not the production sizing baseline. Before deployment, tune container CPU/memory limits and PostgreSQL settings - including memory, connection capacity, WAL/checkpoint behavior, autovacuum, maintenance, and parallelism - against the host resources and measured indexing/query workload; validate pgvector index and query settings separately.
- Every deployment includes digest-pinned Databasus on the internal application network with separately persisted state and PostgreSQL backup prerequisites. The legacy `BACKUPS_ENABLED` setting is ignored. Administrators configure S3-compatible storage or a dedicated network mount through [Dashboard backup management](../operate/backup-strategy.md), with seven-day retention and WAL streaming. A root-owned host service serializes jobs outside application PostgreSQL and monitors live readiness; operator JSON attestations no longer determine readiness. Mount identity checks and a container-start guard reject local-disk fallback. Isolated physical/PITR/pgvector verification measures database recovery; five-minute RPO and four-hour RTO remain targets. Independent host-loss recovery is still an outstanding completion gate.
- The production backup policy must protect the complete PostgreSQL cluster, including the RokoRAG, Keycloak, and Bifrost data; RabbitMQ durable queue state requires its own recovery plan. Physical full/incremental backups with continuous WAL capture are preferred for cluster recovery and point-in-time recovery; logical backups remain useful for selective recovery and portability.
- Backup archives must be encrypted and written to storage outside the application host with defined retention and failure notification. Recovery material for Databasus itself, including its configuration and encryption key, must be protected independently of both the application node and the encrypted archives.
- Successful backup jobs alone do not satisfy recovery requirements. The deployment must perform scheduled restore verification on isolated resources and recurring end-to-end recovery drills against documented RPO and RTO targets.
- Databasus covers PostgreSQL only. ClickHouse/Keeper, FastEmbed model artifacts, deployment configuration, certificates, and secrets require their own coordinated backup and recovery procedures.
- Dashboard and shared navigation expose **Backups** through a dedicated HTTPS gateway listener (default 8445) using the existing hostname/certificate. Console ForwardAuth validates the Keycloak-backed administrator session on every request; Databasus retains its own authorization. Port 4005 remains internal. HTTP-only deployments have no backup browser route. The optional `deploy.py backups ui` loopback tunnel remains a diagnostic tool, not the normal access path; the Linux server needs no GUI.
- Docker setup is required now because Docling will run in a separate container.
- Database connection information belongs in Docker config/secrets and runtime environment variables, not in project source files.
- Saved deployment settings and versioned Docker configs provide non-secret runtime values. Swarm secrets provide purpose-scoped credentials. `rokorag.local.toml` also supports local execution; legacy env-file layouts are not the current deployment interface.
- Human-facing application and operational services share one enterprise identity authority. Each service uses OpenID Connect directly or is protected by a common authentication gateway; production exposes no unauthenticated route around that boundary.
- Keycloak is the reference stable OIDC issuer. It brokers an upstream enterprise OIDC/SAML provider, federates LDAP/Active Directory, or optionally owns local users while applications consume one standards-based issuer and claims contract.
- The RokoRAG console and services with usable native OIDC trust Keycloak directly. Services without usable native OIDC are exposed only through Traefik routes protected by `ForwardAuth` to a Keycloak-aware OIDC session service; OAuth2 Proxy is the reference community implementation. Traefik Proxy Community does not provide the native OIDC middleware documented for Traefik Hub, so the deployment does not depend on that commercial feature. No-auth Console mode is rejected in every environment.
- Provider-specific dependencies are kept outside application authorization logic so another conforming OIDC provider can replace Keycloak later.
- Human identity is distinct from workload identity. Internal services and RabbitMQ clients use restricted networks plus service credentials, workload tokens, or mTLS as appropriate rather than interactive browser sessions.
- Native owns storage access, document authorization and Windows credential custody. Provider credentials are resolved through the shared application gateway. Earlier Keycloak Vault SPI and native-derived infrastructure-secret designs are not implemented gateway capabilities; deployment provisions infrastructure credentials through Swarm secrets.
- Browser and native management traffic uses HTTPS in authenticated development and production. Traefik is the only externally reachable container application endpoint and terminates browser HTTPS; direct container ports are not reachable externally. Container-internal HTTP may remain on the private Docker network. Traffic that crosses that network boundary uses the secure form of its protocol: mTLS for Agent protobuf/gRPC, HTTPS for upstream OIDC, and LDAPS or mandatory StartTLS for LDAP. Plaintext authenticated development requires a separate, explicitly insecure test profile if retained at all.
- Keycloak and the wider production stack run single-node. Redundant identity nodes would not improve end-to-end availability while the required application stack remains dependent on one node, so identity clustering is considered only as part of a future system-wide HA profile. Availability is restored from encrypted off-host backups of databases, identity configuration, keys, certificates, secrets, and other durable state rather than through an HA cluster. Temporary loss of indexing, administration, search, and operational visibility during node recovery is accepted for this RAG workload.
- Recovery procedures must rebuild a clean host, restore identity and application state, restore ClickHouse and Keeper together, and reconcile or re-index canonical source files. RPO/RTO targets and recurring restore drills are deployment acceptance criteria.
- Secret generation policy and Docker secret persistence are independent concerns. The Native Agent is authoritative for the registration, root-key source, derivation contract, and externally supplied secret payloads. Docker Compose secret mounts or Docker Swarm secrets deliver only purpose-scoped runtime values to their consumers; Swarm may additionally persist those derived values for unattended restart. Selecting Swarm does not select how keys are generated. Dynamic storage credentials never enter Docker, and identity-integration credentials continue to use the purpose-restricted Agent broker path.

## 5) Indexing model

- One document record per source file.
- Store chunked vectors under the source file record.
- Each watched folder owns independent include and exclude glob patterns; exclusion wins.
- Scope selection supports the whole dataset, every active watched folder in one storage source, or one independently configured watched folder.
- Folder scope and filename patterns are sourced from the database.
- Deployment exposes one or more read-only storage sources beneath a canonical logical namespace. A storage-source root can be explicitly enrolled as an indexing scope using the relative path `.`; subfolders use normalized source-relative paths. Provisioning a source does not automatically authorize indexing.
- Enrollment records the storage source and relative folder and verifies current read access. Container-local device/inode values are enrollment diagnostics, not durable authorization state. Each full scan verifies every selected source before traversal. Local scans capture fresh mount and folder identities and revalidate them after traversal; Native scans bind directory requests to the Agent's source generation.

### 5.1) Source access and mount baseline

Source-aware watched-folder resolution and recoverable Native Agent root ownership
are implemented. RokoRAG PostgreSQL is the durable authority for non-secret
storage-source configuration as well as watched-folder indexing scopes. The Native
Agent receives that configuration over the authenticated controller channel,
validates it against the host, and keeps only an in-memory working copy.

- RokoRAG distinguishes an administrator-provisioned **storage source** from a Console-managed **watched folder**. A source identifies an accessible filesystem root; a watched folder identifies an independently configured relative descendant with its own include and exclude patterns.
- Indexed file identity is based on `source_id` plus normalized relative path rather than a host path, drive letter, or one global runtime root. This keeps document identity stable when a source is remounted at a different runtime location.
- The canonical `/data/rokorag/sources/native/<source-id>` path is a logical document namespace. It is never a Docker host bind. Application services use the source ID and relative path to request authorized enumeration and content from the Native Agent.
- The Windows Native Agent supports approved local NTFS paths and SMB 3.x sources. SMB is the network filesystem for the Windows deployment profile because Windows security descriptors and Active Directory SIDs can propagate through it for native authorization evaluation. NFS is not supported by the Windows Agent because Windows UID/GID and NFS ACL translation cannot provide the required Windows authorization semantics.
- The Linux Native Agent owns NFS and local POSIX sources. It may support SMB through a Linux provider only after that provider defines equivalent authorization semantics; platform-neutral contracts retain all source kinds even when one Agent implementation does not support all of them.
- A dedicated native **Agent** is the host storage, file-authorization, and secret-custody boundary. One installed service contains separately modular **Storage Services**, **File Authorization Services**, and **Credential Broker** capabilities. Storage Services own host-side application of the desired source registry, mount and connection management, observed source health, directory enumeration and reconciliation, source-relative file access, and change monitoring. File Authorization Services own platform-native identity attestation, security-descriptor or ACL retrieval, group-context resolution, and access evaluation. The Credential Broker owns secret creation, rotation, lookup, and deletion through the host OS credential facility. Ordinary API, workflow, and embedding workers receive none of these host privileges or storage credentials.
- The Windows Native Agent is a C#/.NET Windows Service. It owns local NTFS access, native SMB connections, Windows filesystem notifications, Windows Authz evaluation, identity attestation, and Windows Credential Manager access under its dedicated service identity. A group managed service account is the preferred domain deployment identity: approved share and filesystem permissions are granted to that gMSA, and the Agent accesses the source without storing an SMB password. The Linux Native Agent implements the same protobuf contracts using native Linux storage, authorization, and credential adapters; its implementation language remains independently selectable.
- A Windows SMB source may be configured as a UNC path or as a mapped network-drive path. UNC is recommended because it is independent of drive-letter assignment, but the Agent does not reject a mapped drive merely because of its form. Enrollment and health checks always run under the Agent service identity, so a mapped drive is usable only when it is visible and readable in that service logon context; an administrator's interactive mapping is not assumed to be visible to the service.
- The Agent preserves the operator-supplied UNC or mapped-drive path as native source configuration and does not silently rewrite it. For a mapped drive it separately observes the current remote target and incorporates that binding into the opaque mount generation. It revalidates the drive-to-remote binding after service restart and before inventory finalization. A missing mapping makes the source unavailable; a mapping changed to a different target invalidates open inventory and fails closed rather than treating the replacement or underlying path as the enrolled source.
- Native source paths and provider settings are non-secret desired configuration stored in PostgreSQL and sent only over the authenticated controller channel. Runtime UNC sessions, mount handles, file handles, mount generations, and credentials remain private Native Agent state. Credentials embedded in a UNC path are not accepted. The Agent streams source content through the bounded internal file-read contract.
- Adding, updating, or removing sources changes desired configuration in PostgreSQL and must not require recreating the Docker application stack. RokoRAG assigns and retains the stable source UUID; Agent configuration operations accept that caller-specified UUID idempotently. The Windows Agent applies local NTFS and SMB sources; the Linux Agent applies local POSIX and NFS sources. Adding watched folders beneath any healthy source remains a Console/database operation.
- The Native Agent serves the HTTPS management surface used to configure roots and credentials. Storage credential forms remain Native-owned. Provider API keys are entered in the Console and forwarded transiently to the purpose-scoped Native Store RPC. Storage-facing contracts publish only non-secret source descriptors, health, capabilities, authorization decisions, and mount generations to Docker through authenticated mTLS protobuf/gRPC; they expose operations rather than a general-purpose secret retrieval API.
- The Console separates Watched Folders configuration from the Indexing page. Indexing shows aggregate and per-folder job sections with Sync, Full re-index, scheduling, and cancellation. Add-folder actions are source-specific, and a watched folder is never shown as an unrelated global entry that an operator must correlate back to a source.
- Source filesystems are accessible only to the Native Agent. Server-side share/export permissions and the Agent service identity remain authoritative; application containers receive file content only through the bounded authenticated storage contract.
- A provisioned source root is never automatically indexed. The Console permits explicit enrollment of a healthy source root or its descendants, and each source and watched-folder boundary is resolved after symlinks, junctions, or other filesystem indirection before containment is accepted.
- Source identity validation is source-aware. The current container implementation resolves the exact source-root record in `/proc/self/mountinfo`, preventing an absent mount from exposing an underlying fallback directory. The mount record and current folder device/inode are captured at scan start and compared again after traversal. They are deliberately reacquired after process or container restart because mount IDs and `st_dev` are runtime-local. Each Native Agent storage provider supplies an equivalent mount-generation token; on Windows that token distinguishes the current local volume or SMB remote target, including a mapped drive's current binding. An unavailable or mid-scan replaced source stops discovery and never produces absence-based deletes; file tasks already accepted remain valid observations for their paths.
- Current measurements show that parsing and embedding, rather than source-file transfer, constrain indexing throughput. The Windows design therefore favors native local NTFS and SMB access under one permission model rather than a separate Windows NFS path. Large namespace discovery still avoids redundant metadata and open operations and persists reconciliation state independently of embeddings.

#### Native Agent scope and reconstructible local state

The Native Agent is deliberately a narrow privileged capability service, not a second RokoRAG application backend. Its public operations are limited to applying desired source configuration, reporting health, native storage access, source-relative enumeration and reads, filesystem change observation, credential custody, registered infrastructure-secret derivation, and platform-native file authorization. Its management surface exists only to configure and diagnose those capabilities.

Watched folders, include and exclude patterns, indexing profiles, document inventory, job progress and result receipts, parsing, embeddings, search behavior, application reporting, and general Keycloak administration remain in the Docker application and its PostgreSQL database. The Agent has no PostgreSQL or RabbitMQ connection and does not call application services to make indexing decisions.

The Agent does not require an embedded or external database. PostgreSQL owns the desired source snapshot: stable source UUIDs, display names, source kinds and paths, non-secret provider settings, desired active states, and monotonically increasing configuration revisions. The Agent validates the snapshot structure and revision, applies the complete snapshot atomically, and then reports host-access status for each root. Stale snapshots are rejected, and replaying the same revision is idempotent.

The Agent keeps an in-memory working copy that is never required to recover the
source registry. Loss or reinstallation of the Agent is recovered by pairing it
and replaying the PostgreSQL snapshot with the same source UUIDs. Until the current
snapshot has been applied, storage readiness fails closed and watchers,
inventories, and file reads do not start.

Durable host security state remains local because it cannot be reconstructed safely from PostgreSQL. This includes the Agent machine identity and private key, controller pairing records, root-key-source configuration, credential aliases needed to locate OS-managed secrets, and separately protected credential-store entries. Credential bytes remain in Windows Credential Manager or the selected Linux OS-backed credential store. Health, filesystem handles, authenticated storage sessions, inventory leases, mount generations, mapped-drive observations, and watcher cursors are runtime state and are reacquired after restart. A catastrophic Agent loss can require re-entry of storage credentials even though source identities and indexed data are preserved.

Static bootstrap settings such as listener ports, certificate locations,
trust-bundle location, and the Agent data directory remain in `appsettings.json`
or equivalent packaging configuration. During a coordinated upgrade, a legacy
`agent-state.json` is read once and removed only after its roots have been imported
into PostgreSQL and the resulting snapshot has been applied. Watched folders and
indexed-document state remain only in the Docker application. Operational and
audit history is emitted as structured logs.

### 5.2) Native permissions and credential baseline

Native authenticates one paired application identity, not individual services.
Trusted services on the private gateway network share its allowlisted operations,
including provider-key Store, Status and Resolve. The gateway-to-Native connection
uses mTLS; service-to-gateway traffic is private HTTP. Endpoint binding constrains
credential lookup but does not prevent misuse after a raw key is returned.

Windows Credential Manager holds provider and storage credentials under the service
account. Storage credentials use the local Native credential dialog and protected
pipe; provider keys are entered in Console and forwarded transiently. Document
operations still require user tokens and Native file-access checks. See
[Native pairing](../operate/native-pairing.md), [provider credentials](../reference/native-protocol/provider-credentials.md)
and [storage](../reference/native-protocol/storage-provider.md).


### 5.3) Native Agent demarcation and Docker contract

The Native Agent is a host-side policy-enforcement point, not another workflow engine or a general remote shell. The protobuf definitions are the language-neutral source of truth shared by the C# Windows service, a future Linux implementation, the Python Docker clients, and the Keycloak Vault SPI. The initial package is versioned as `rokorag.native.v1`; incompatible changes require a new package and a negotiated migration rather than changing the meaning of an existing field.

#### Ownership boundary

| Concern | Authoritative owner | Boundary rule |
|---|---|---|
| Desired source definition, non-secret connection metadata, stable source UUID, desired active state, and configuration revision | RokoRAG PostgreSQL and Console | RokoRAG retains source identity with the index and sends versioned snapshots to the paired Agent. |
| Observed source health, filesystem sessions, mount points, filesystem handles, mount generations, and change subscriptions | Native Agent Storage Services | The Agent validates desired configuration against the host and reports what it can currently access. Runtime handles and mount privileges never enter Docker. |
| Storage and provider credentials | Native credential broker and Windows Credential Manager | Storage credentials remain internal to Native. The paired application may store, check and resolve endpoint-bound provider credentials. Infrastructure secrets are provisioned separately by deployment into Swarm. |
| Current ACLs, security descriptors, group context, and access decisions | Native Agent File Authorization Services | Docker receives a decision and decision metadata, never authority to calculate or override the native result. |
| Watched-folder enrollment, include/exclude rules, indexing profiles, and desired indexing scope | RokoRAG PostgreSQL and Console | A source becoming healthy never enrolls or indexes a folder automatically. Paths are stored relative to the source UUID. |
| Task delivery, retries, aggregate job progress, and indexing disposition | RabbitMQ, file runners, and RokoRAG PostgreSQL | The Agent serves authorized filesystem operations; it does not own application job state. Automatic event ingestion remains planned. |
| Parsed content, embeddings, search ranking, and indexed-document lifecycle | Docker application services and PostgreSQL | The Agent neither parses content nor owns the index. File content is streamed through authorized application operations and is never placed in broker task payloads. |
| Human identities, groups, roles, and browser sessions | Keycloak | The Agent validates Keycloak-issued management tokens after bootstrap but does not become an identity provider. |

The RokoRAG-assigned `source_id` is the only durable cross-boundary source identity. The Agent accepts that UUID in idempotent configuration operations and never substitutes a new identity during recovery. Every filesystem request uses that UUID plus a normalized source-relative path. Paths use `/` as the contract separator, reject absolute forms, `..`, NUL, alternate data-stream syntax where applicable, and any value that escapes after native canonicalization. Case comparison is a source capability rather than a caller-selected option.

#### Logical protobuf surfaces

Chat identity resolution stays inside Native. The query backend validates the chat
token through Native and receives only `active`, then sends the provider, token,
and candidate files through `AuthorizeChatBatch`. Native resolves the identity,
checks document permissions, and returns correlated `ALLOW`, `DENY`, or
`INDETERMINATE` decisions without a SID or search-result content. The Docker query
backend applies only `ALLOW` decisions to its candidate results before assembling
the response. It excludes denied and indeterminate candidates; missing, unmatched,
or malformed decisions and authorization failures abort the request. The old
`AuthorizeBatch` RPC remains declared for wire compatibility but is not served or
allowed by workload policy. Matching Native and RokoRAG updates are required.

ChatGPT and Claude use the Entra flow in section 5.4. The earlier Entra
browser-callback broker was replaced with direct Entra OBO/Graph resolution.
Legacy Okta managed grants remain Claude-only.

The generated gateway and Native application policy allow the following gRPC
operations for the same paired application identity. This is an application
allowlist, not a separate permission set for each service.

| Service | Allowed operations |
| --- | --- |
| AgentControl | GetAgentInfo, ListSources |
| StorageData | ListDirectory, ScanFiles, WatchFileChanges |
| FileAuthorization | AuthorizeChatBatch, ReadSourceDocument |
| ProviderCredential | Store, Status, Resolve |
| Standard gRPC health service | Check, Watch |

The gateway also forwards the application storage-controller HTTP path.
Pairing administration is not forwarded. Proto declarations and earlier design
proposals are not evidence that an operation is implemented or gateway-accessible.

RokoRAG owns desired source configuration and lifecycle intent. The Console writes
that durable state and the backend applies complete, versioned snapshots with
caller-assigned source UUIDs through the Agent's paired-controller route; probes
and observed health still come from the Agent. Local management retains separate
pipe-derived authority for bootstrap and credential custody. See
[Native sources in Watched Folders](../configure/watched-folders.md) for the current
behavior and recovery design. Credential entry and rotation are not implemented
by these Console controls.

Representative contract objects carry the following information:

- `AgentInfo`: Agent instance UUID, host platform, semantic contract versions, enabled capabilities, and server time.
- `SourceDescriptor`: source UUID, display name, source kind, desired and observed lifecycle states, health reason code, monotonically increasing configuration revision, current opaque mount generation, path-comparison capability, and observation time. It contains no secret or credential-store key.
- `RelativePath`: normalized relative path and source UUID. It is never interpreted relative to a Docker working directory.
- `FileEntry`: relative path, entry kind, size, modification time, and an opaque file-version token suitable for a later stable read. Native file identifiers and security descriptors are not exposed unless a future version establishes a specific need.
- `InventoryLease`: random lease UUID, source UUID, source configuration revision, mount generation, and expiry. It is a bounded consistency guard, not a promise that a remote filesystem is frozen.
- `FileChunk`: bounded bytes, ordinal, and an end-of-file result containing the final file-version token. `ReadFile` rejects a stale expected version and verifies stable metadata before and after streaming.
- `SourceEvent`: source UUID, monotonically increasing per-Agent sequence, relative path, event class, observed file-version token when available, and an overflow/reconciliation marker. Delivery is at least once; consumers deduplicate by Agent instance and sequence. A sequence gap or overflow always requests reconciliation.
- `AuthorizationItem`: item identifier, source UUID, relative path, and requested access. `AuthorizeChatBatchRequest` carries the chat provider and caller credential at batch level; Native resolves the SID internally.
- `AuthorizationDecision`: `ALLOW`, `DENY`, or `INDETERMINATE`, plus a non-secret reason code and authorization observation time. Both `DENY` and `INDETERMINATE` are excluded from search results.
- Historical proposal: Keycloak-specific secret resolution is not an operation exposed by the current shared gateway.

#### Infrastructure secrets and pairing

Deployment generates infrastructure credentials directly into Swarm secrets and
reuses their saved names and fingerprints. It does not derive them through Native
or require a SPIRE trust domain. Native provider credentials are a separate
Windows Credential Manager facility.

Protocol 3 enrollment pairs one Docker application before application deployment.
Setup persists its key and authorization so interrupted enrollment can retry
without changing identity. Routine updates reuse the pairing; host maintenance
renews its certificate and updates only the gateway. See
[Native pairing](../operate/native-pairing.md) for installation and recovery.

Earlier file-token, per-workload SPIRE, native-derived DeploymentSecrets and KMIP
bootstrap designs are superseded proposals, not installation requirements.

#### Inventory and file-read protocol

1. The indexing worker sends selected roots, nested ownership exclusions, and include/exclude file globs in one `StorageData.ScanFiles` request. Native owns recursive traversal and file filtering.
2. Native enumerates directories separately from candidate files. It derives safe filename search masks (for example `*.pdf`) for file enumeration, applies the complete globs before opening file handles, and prunes excluded subtrees and branches incompatible with path-specific includes. Globs match basenames, root-relative paths, or canonical virtual paths, case-insensitively. A basename include such as `*.pdf` still requires visiting eligible directories because matching files can occur anywhere below them. Native sorts the remaining directory/file entries by ordinal name and visits them depth first. Each emitted file carries a root index and relative-path cursor; unrelated files are not streamed.
3. A dedicated Docker scan consumer validates received paths and publishes confirmed RabbitMQ tasks concurrently. Independent observation writes and contiguous checkpoints cover both publication and observation success. Stable message IDs and result receipts make recovery idempotent; PostgreSQL does not store a pending task backlog.
4. Resume skips paths at or before the accepted cursor, including whole earlier subtrees. The cursor file need not still exist. Files inserted before that boundary require the change stream or a later scan.
5. Native emits an explicit completion record only after successful traversal. EOF or a transport error alone cannot unlock reverse deletion checks. Accepted files are handed off before those checks begin.
6. Native scan enumeration holds neither the per-source content semaphore nor file/directory handles across a network write. Metadata and content reads can proceed while the scanner is paused. File content currently uses the paired controller HTTP binary streaming API and stays out of broker task payloads.

An unavailable source never looks like an empty source. No listing, read, authorization, or validation failure can be converted into absence-based deletion. Source removal produces a tombstone/state transition; purging already indexed documents remains an explicit application operation.

#### Transport, identity, and authorization

The Docker application is one trusted application. Trusted services call one
Envoy gateway over HTTP/gRPC on the private `native-access` network. The gateway
publishes no host port, does not join the general application network, and
authenticates to Native using the application's certificate over mutual TLS.

Native authenticates the paired application and enforces allowed operations.
Neither Native nor the gateway assigns separate credential permissions to
Console, indexing workers, or the model gateway. Network membership restricts
direct reachability; it does not identify or authorize individual services.

Only the gateway holds the application private key at runtime. Root-owned host
setup and maintenance retain that key for renewal and recovery. A compromised
trusted service with gateway access can exercise application-level permissions,
including provider credential resolution and replacement for known bindings.
A compromised gateway or Docker administrator can use the application credential.

Provider keys remain in Windows Credential Manager until retrieved for use.
Purpose and endpoint binding restrict credential lookup, not what a caller can
do with a returned key. Document operations still require their end-user token
and Native file-permission checks; transport identity alone is insufficient.

[Native pairing](../operate/native-pairing.md) is the authoritative description of this
boundary, credential exposure, certificate maintenance, revocation and recovery.
Per-service segregation is not a current implementation guarantee.

#### Errors, audit, and availability

The wire contract uses stable reason enums plus canonical gRPC status codes. `INVALID_ARGUMENT` reports malformed identifiers or relative paths; `NOT_FOUND` reports an unknown source or file; `FAILED_PRECONDITION` reports an unhealthy source, expired lease, or stale generation; `PERMISSION_DENIED` reports that the authenticated workload may not call the operation; and `UNAVAILABLE` reports a transient Agent or dependency failure. A search subject's file denial is an `AuthorizationDecision`, not an RPC error. Human-readable messages are sanitized and are not contract fields.

Every call receives or creates a correlation UUID. Audit records contain the authenticated workload identity, operation, source UUID where applicable, result code, latency, and byte/item counts. They never contain credentials, credential aliases exposed outside their authorized scope, subject tokens, file content, security descriptors, or unredacted native paths. Loss of the Agent, its OS credential backend, certificate validation, AD connectivity, or current filesystem authorization fails closed. Docker may show last-observed health as stale but cannot continue reads or authorization from cached success.

### 5.4) Query-time security trimming and enterprise identity

Single-user chat authentication retains the Windows-owner flow described above.
Direct Microsoft Entra integration is the enterprise authentication direction.
ChatGPT and Claude read one installation-wide Native identity selection while
keeping separate connector runtimes and grants. Native's OBO/Graph resolver is
implemented with mocked provider-response tests; real Entra configuration,
connector OAuth, and token renewal still require live acceptance. Okta is not a prerequisite, and Kerberos delegation is out of
scope. Existing Okta code is retained but further integration work is deferred.
This supersedes the client-signed SID proposal and Entra OIDC broker.

Management identity, calling-client identity, and search-user identity are separate.
Keycloak protects the management plane. Enterprise search identifies the individual
employee through a verified provider credential; indexing-account permissions must
never substitute for that employee's permissions. The target supports organizations
with 170,000 employees without manual RokoRAG user enrollment or approval codes.

#### Entra flow

1. Administrators configure the connector OAuth client, Entra applications,
   permitted users/groups, delegated permissions, and consent centrally.
2. The chat client obtains an Entra user access token intended for RokoRAG's API and
   sends it with its MCP request. RokoRAG forwards the credential to Native through
   the authenticated internal connection.
3. Native validates signature, issuer, tenant, audience, expiration, and required
   delegated permissions, identifying the user by validated `tid` and `oid`.
4. On a SID-cache miss, Native performs Entra's on-behalf-of (OBO) exchange for a
   delegated Microsoft Graph token, then requests
   `GET /v1.0/me?$select=id,onPremisesSecurityIdentifier`.
5. Native verifies the returned user identity and caches the AD SID. The Graph
   token and SID remain inside Native; neither is returned to the chat client or
   RokoRAG backend. No custom SID claim is required in the client-facing token.
6. The Docker query backend searches its index and sends candidate source UUIDs,
   relative paths, and the caller's RokoRAG token to Native. Native resolves the SID
   internally, evaluates file read access, and returns correlated authorization
   decisions. Docker retains only candidates explicitly allowed by Native when
   assembling search results and returns those results to the chat client. Native
   does not execute the search or return trimmed search-result content.

The incoming token must be intended for the application performing OBO; a token
issued for Claude itself or Graph is not interchangeable. See Microsoft's
[OBO flow](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-on-behalf-of-flow)
and [Graph user lookup](https://learn.microsoft.com/en-us/graph/api/user-get?view=graph-rest-1.0).
Claude's own enterprise SSO login and authorizing the RokoRAG connector are separate
transactions. Connector OAuth may reuse an existing Entra browser session, but
consent and tenant policy can still require interaction. Do not assume Claude's
SSO token is usable by RokoRAG. No per-employee RokoRAG enrollment is required.

Access-token renewal is separate from SID caching: the connector must acquire a
fresh RokoRAG access token through its OAuth lifecycle when the previous token
expires. Native validates every incoming token, including cache hits. After the
30-minute SID cache expires, the next authorized request repeats OBO and the Graph
lookup. Neither event should require restarting either app. Live acceptance must
verify this lifecycle; mocked resolver tests alone do not establish it.

#### Deferred Okta implementation

The following describes retained code, not a requirement for Entra customers or
a completed real-provider interoperability test. Revisit it only if demand warrants.

1. Administrators configure Claude enterprise-managed authorization, Native's
   resource authorization server, and permitted users/groups. Map AD `objectSid`
   into an administrator-controlled Okta user-profile attribute.
2. Claude obtains an Okta ID-JAG and exchanges it at Native's authorization
   endpoint. Native validates signature, issuer, audience, client, resource,
   scopes, lifetime, and replay protection.
3. Native automatically issues a five-minute RokoRAG access token identifying the
   user without including their SID. This exchange happens per user without
   enrollment or additional sign-in prompts; Claude repeats managed authorization
   when needed.
4. On a SID-cache miss, Native retrieves the verified user's mapped AD SID through
   the Okta Users API. A Native-held OAuth service application uses
   `okta.users.read` with appropriately restricted administrative permissions.
   Its directory-read authority does not grant document access to the user.

Okta's session `sid` is not the Windows AD `objectSid`. The latter is required for
Windows ACL checks. The protocol is
[MCP enterprise-managed authorization](https://modelcontextprotocol.io/extensions/auth/enterprise-managed-authorization);
the directory prerequisite is
[Okta's AD SID mapping](https://support.okta.com/help/s/article/changing-custom-username-for-app-to-active-directory-objectsid-issue?language=en_US).
Claude currently documents Okta support for managed authorization; this does not
establish that its managed flow supplies an Entra token usable for OBO. See
[Claude's managed authorization documentation](https://support.claude.com/en/articles/15537633-authorize-mcp-connectors-for-your-entire-organization).

#### Shared Native boundary, cache, and acceptance

- Provider-specific resolvers converge on Native's file authorization service.
  Initially select one enterprise identity provider per installation. Keep
  single-user/dev mode separate. Provider credentials remain in Native's protected
  storage; the administration UI exposes only non-secret configuration and status.
- Cache identity-to-SID mappings by provider, validated issuer/tenant, and immutable
  user ID for a configurable **30-minute absolute TTL** from successful resolution.
  Hits do not extend expiry. Use a bounded in-memory cache (200,000 entries by
  default), consolidate concurrent lookups, and clear affected entries on provider
  configuration changes.
- Validate incoming credentials and required access on every request, including
  cache hits. SID caching is separate from document authorization and does not
  promise immediate account or permission revocation.
- Native evaluates the resolved user's access to candidate files. RokoRAG returns
  no protected paths, titles, snippets, or content before trimming. Invalid
  credentials, missing/malformed SIDs, identity mismatches, expired-cache lookup
  failures, and indeterminate file authorization fail closed, with no indexing
  identity fallback. Honor provider throttling with bounded retries and timeouts.
- Automated unit tests use injected HTTP responses to cover token validation,
  OBO request construction, identity matching, failed lookups, concurrent misses,
  eviction, and exact 30-minute expiry. Builds and unit tests require no cloud
  account. There is no authentication emulator or special test build.

#### Real Entra acceptance environment

Use an isolated Entra workforce tenant with the app registrations and delegated
Graph `User.Read` consent described in [enterprise chat setup](../configure/chat-clients/native-chat-setup.md#enterprise-chat-identity).
First validate Claude's browser authorization, RokoRAG-audience token delivery,
Native OBO, and Graph `/me` identity lookup. Cloud-only users can exercise that
protocol, but cannot prove Windows SID resolution: `onPremisesSecurityIdentifier`
comes from synchronized AD users, not arbitrary local Windows accounts. See the
[Graph user property reference](https://learn.microsoft.com/en-us/graph/api/resources/user?view=graph-rest-1.0).
Entra Free licensing does not guarantee eligibility to create additional workforce
tenants; check [tenant creation requirements](https://learn.microsoft.com/en-us/entra/fundamentals/create-new-tenant).

For full acceptance, synchronize two test AD users and run normal Native against
files with distinct direct and group-based permissions. Verify each user sees only
permitted passages, missing-SID users are denied, and no SID or Graph token appears
in RokoRAG responses, client-facing tokens, or diagnostic logs. Continue searches past
access-token expiration and 30 minutes without restarting. Verify fresh credentials
work, expired credentials fail even on cache hits, and expired SID lookups fail
closed during an Entra/Graph outage. These live checks remain pending; unit tests
are not evidence of Claude/Entra interoperability.

#### Returning from the removed authentication test build

Stop the old Native process, run `scripts/build.ps1 -Configuration Debug` (or
`Release`) in the Native repository, then start `scripts/run.ps1`. The run script
rejects a saved selection of the removed AuthTest build and instructs rebuilding.
Rebuild/deploy RokoRAG with `uv run python scripts/deploy.py update --rebuild`.
Use normal Native state and credentials, not the former `.auth-test` identity
directory or test provider settings. Existing test files and secrets are not
automatically deleted or converted into production credentials.

An installation paired with the normal Native identity can reuse that pairing.
An installation paired with the former test identity can explicitly replace its
pairing through the [local recovery prompt](../operate/pairing-initialization.md#recovering-a-changed-local-native-identity).
This is limited to local Windows development: the protected Native pipe authenticates
the process, the operator approves the displayed identity change, and Docker verifies
a new pairing before application rollout. Pending replacement state supports retries;
remote and unapproved mismatches fail closed. No build-mode metadata is required.
To replace a paired application, create a new authorization with the elevated
Native pairing-code helper and enroll from Linux setup. Existing access stays
active until enrollment succeeds; replacement revokes old pairing access and chat
sessions while retaining settings and indexed data. See [Native pairing](../operate/native-pairing.md).

### Native identity lifecycle and administrative recovery

Native preserves its Windows CNG identity across application updates. Linux
preserves its paired application identity under the installation state directory.
The host maintenance timer renews the application certificate with the same key
and updates the gateway, not each consuming service.

Address changes verify the existing Native identity. Missing identity keys or an
explicit pairing replacement require administrator action; connection failures
do not trigger silent identity replacement. Native permits one active application
pairing, and replacement revokes the old pairing without deleting application data.

Use [Native pairing](../operate/native-pairing.md) for current commands and recovery behavior.
Earlier refresh-pairing file packages and SPIRE trust-bundle recovery instructions
are superseded. Pairing recovery cannot reconstruct lost encrypted credentials.

## 6) Scan and file processing

1. The API persists a job and publishes a scan request. A scan worker prepares
   the immutable watched-folder scope and connects to native `ScanFiles`.
2. Discoveries publish directly to RabbitMQ with confirmation. Defaults are 64
   outstanding publications and 1,000 buffered records or 4 MiB, whichever comes
   first. An independent observation writer flushes every 100 records or 250 ms.
3. The explicit native completion record marks traversal completion. Discovery
   completion requires all publications confirmed and observations committed.
   A contiguous cursor/count checkpoint covers both operations for retry recovery.
4. Only successful traversal plus consumer drain permits deletion reconciliation.
   Reconciliation is limited to the selected folders and verifies missing paths;
   interrupted, cancelled, or failed traversal never establishes absence. Already
   published valid file work is not retracted because traversal later fails.
5. Reconciliation starts without waiting for parsing or embeddings. Uniquely keyed
   result receipts and job counters commit together, preventing duplicate counts.
   Overall completion waits for reconciliation and terminal file results.

File queues are selected by a stable hash of the canonical path. Durable quorum
queues use single-active-consumer and prefetch one. A runner parses, embeds bounded
chunk batches, saves them, records the result, and acknowledges the task. Retries
hold that queue while other queues can progress. Broker redelivery is expected;
receipts suppress completed replays, and generation-aware writes remain idempotent.
Session advisory locks fence overlapping attempts after a connection loss; they do
not assign tasks or create a database-backed execution backlog.

Sync checks metadata and then content identity when necessary. Full re-index
bypasses unchanged detection. Watched-folder retry policy controls failed/partial
files on subsequent Syncs: every Sync, cooldown, or explicit retry only. The
Indexing page can explicitly retry those files. Scan retry settings are configurable;
the file runner currently has a shared five-failure budget (making that configurable
remains work). Parser timeout/admission settings are separate from that failure budget.
Cancellation is scoped to a job/run; its queued tasks are discarded when consumed,
without purging other folders' work. Saved chunks survive interruption or partial
failure; complete-file identity advances only after successful completion.

## 7) Change discovery and monitoring

Manual and scheduled scans are implemented. The scan worker checks due schedules;
there is no separate scheduler service. Interval, daily, weekly, monthly, and cron
schedules use a selected timezone, warn below ten minutes, and avoid overlapping
active jobs for a folder. See [Console operations](../configure/watched-folders.md).

Automatic Native Agent create/update/delete delivery is not enabled. Its future
contract must define stable IDs, ordering, bounded delivery, and recovery after
startup, disconnection, overflow, directory changes, and lost delete events.
Verified rename/move reuse must be revalidated with that producer; ordinary scan
reconciliation should not be advertised as automatic move detection. Enterprise
NAS journals, vendor feeds, and partitioned inventory remain research work.

## 8) Parsing, embeddings, and backpressure

Plain text uses a bounded reader. Supported document formats use Docling and the
hierarchical chunker; OCR behavior is deployment-configurable. The synchronous
Docling response is temporarily spooled as JSON and incrementally decoded. It is
not a stream of JSONL chunks from Docling. No durable parser-output handoff table
or intermediate embedding queue is used. Losing temporary output causes retry
from the source; successfully saved chunks retain value.

Runner buffers are bounded, but Docling conversion RAM is not bounded by that
limit. Representative large scanned PDFs, peak temporary disk/RAM, and conversion
kill/recovery tests remain necessary before publishing document-size guarantees.

FastEmbed handles local inference; Bifrost proxies cloud embeddings. Both return
vectors to the runner, which owns database writes. Deployment selects CPU/GPU
images and GPU assignments, checks driver compatibility, and configures pipelines
and parser/embedding processors. Total stage processors cannot exceed pipelines;
replicas divide capacity with at most four configured processors per replica.
That admission limit is not a cap on all internal PyTorch/BLAS/OCR CPU threads.

## 9) Context parsing and retrieval

Post-index context enrichment, classification-specific context parsers, and video
frame descriptions remain future work. OCR text extraction is already supported;
semantic image description is a different capability. Vector persistence exists,
and the search API uses HNSW acceleration with exact fallback. See
[Search API](../reference/search-api.md) and [Search indexes](../operate/search-indexes.md).

## 10) Observability and Console

SigNoz owns detailed operational logs. RabbitMQ exposes waiting/unacknowledged
queue counts; the Console labels acknowledgement rate as throughput per minute,
which is not necessarily successfully indexed files per minute.

Watched Folders manages sources, rules, and Sync retry policy. Indexing has aggregate
and per-folder job totals, Sync/Full re-index/schedule/cancel actions, issue details,
and live file progress limited by configured pipelines. No Text is distinct from
Unchanged. Completed counters can be cleared without deleting indexed content.
Watched Folders polls status/count fragments every ten seconds and edits existing
DOM text/attributes, preserving tables and dialogs. Tailwind CSS is compiled during
Console builds; HTMX remains a pinned external browser asset.

The Dashboard is primarily navigation. Historical throughput charts and broader
capacity statistics remain work, rather than being inferred from raw log counts.

## 10.1) First-install identity bootstrap

Host setup configures Keycloak Personal or enterprise OIDC identity. There is no
browser claim wizard or no-auth Console mode. `/setup` directs the administrator
to finish host setup or sign in. Keycloak owns passwords. Console requires the
administrator role and CSRF validation for writes. Sessions have a 12-hour absolute
lifetime and 30-minute idle timeout. See [Identity setup](../configure/administrator-sign-in.md).


## 11) Python runtime policy

- Use Python 3.13 until a concrete compatibility issue requires backing off.
- The microservices split reduces the chance that a single interpreter version will block the whole system.
- Prefer resolving compatibility locally in the affected service rather than downgrading the entire stack preemptively.

## 12) Task placement in the Docker stack

- `rokorag`: API, configuration, and job-start services.
- `scan-worker`: RabbitMQ scan consumer and scheduled-Sync loop.
- `indexing-worker`: file-queue consumers running the shared file pipeline.
- Docling: separately configured parsing/OCR replicas with optional GPU execution.
- FastEmbed: separately configured CPU/GPU inference replicas and model cache.
- BiFrost (`bifrost` service): model routing. PostgreSQL owns the application catalog.
- `native-configuration-worker`: reapplies saved folder and chat configuration through the shared gateway after either application restarts and retries after connectivity returns.
- Console: configuration, job reporting, and administrative UI.

There are no Temporal servers, workers, dispatchers, or replay/cutover execution
paths. Development upgrades do not preserve unfinished work from the old engine.
Changing the filename queue count requires an empty development backlog so the
same path cannot execute concurrently under two different hash layouts.

## 13) Internal Python application layout

`app/workers/pipeline_worker.py` owns broker consumption. `app/services/file_runner.py`
sequences file stages; `corpus_reconciliation.py` records a bounded durable scan
inventory, reconciles discovered files, and removes confirmed-missing leftovers
before publishing Sync work or creating full-rebuild items. `bulk_index_job_service.py`
owns job reporting; `sync_schedule_service.py`
handles scheduled starts. Shared broker/configuration code lives under `shared/`.
Parsing, embedding, persistence, native access, API schemas, and Console presentation
remain separate modules. Add stages through these boundaries rather than introducing
another workflow engine or database task scheduler.

## 14) Implementation backlog

The step-by-step implementation order is tracked separately so this document can stay focused on architecture and boundaries.

## 15) Schema management policy

- Do not auto-create the database schema from application startup code.
- Manage schema changes manually using versioned `.sql` files.
- Name schema files consistently with application tag versioning so the database state can be matched to an app release.
- Use dbmate as the SQL migration runner.
- Database migrations are managed by dbmate through a short-lived `one-time-db-migrate` container.
- Production deployments should build and run a versioned `rokorag-db-migrate` image once per release.
- Shared database prerequisites live in `deployment/sql/migrations/global-db/001_bootstrap.sql`.
- Each service baseline lives in `deployment/sql/migrations/<service>/001_app_schema.sql`.
- Each service tracks migrations in its own schema-local `schema_migrations` table.
- The service order and migration table mapping are declared in `deployment/sql/dbmate.toml`.
- Version-to-version changes belong under the owning service folder in `deployment/sql/migrations/`.
- Use one RokoRAG application database with service-owned schemas. Identity and model-management services retain their own persistence. RabbitMQ stores its own durable queue state; no current Temporal persistence is required.
- The active application schemas are `admin`, `crawl`, `indexing`, `ai`, and `ops`. The legacy `queue` schema remains temporarily for migration compatibility but is no longer used at runtime.
- Keep one application database connection pool; use schema-qualified SQL for ownership boundaries.
- The retired `litellm` schema is retained for historical data. BiFrost uses container-local SQLite routing state backed by the authoritative PostgreSQL `ai` records.
- Create indexes as part of the schema file when we know them; if we defer any, call that out explicitly so they are not forgotten.
- If circular references show up, create foreign key constraints separately from table creation instead of forcing inline references.

## 16) Model/entity catalog

- The model/entity mapping is documented in `../../server/docs/MODEL_ENTITY_CATALOG.md`.
- Keep the SQL file and the Python dataclass definitions aligned with that catalog.

## 17) Monorepo and release model

The monorepo migration is complete. `../../server` contains Python services, deployment
and build coordination; `win-native/` contains the .NET service and contracts;
`clients/claude-desktop/` contains the Go desktop proxy. One commit identifies
cross-component changes; old Cross-Repo-Change trailers are historical metadata.

Release CI builds both applications from the same checkout. Windows receives a
Native ZIP; Linux receives a Docker TAR with manifests and optionally bundled
images. Publish matching releases and retain source and artifact digests. See
[release bundles](../install/release-bundles.md) and [release compliance](../release/compliance.md).


## 18) Transitional infrastructure decision

- Docker stance: establish Docker immediately so Docling, PostgreSQL, and the rest of the runtime stack can be containerized.
- Database stance: PostgreSQL is part of the Docker deployment now.

## 19) Docker stack scope

The saved Swarm deployment provisions RokoRAG, Console, scan/indexing workers,
RabbitMQ, PostgreSQL/pgvector, Docling, FastEmbed, Bifrost, Traefik and the enabled
identity/observability/native-trust services. Actual image versions, ports and
runtime settings come from `deployment/swarm/stack.template.json`, validated
settings, and generated Docker configs; old Compose notes are not deploy instructions.

`scripts/deploy.py update` detects source/configuration changes and rebuilds affected images.
Both Console Dockerfiles compile Tailwind in a Node build stage; the Python image
serves generated CSS without a browser compiler. Direct local Python development
uses the checked-in stylesheet; see [CSS development](../../server/console/styles/README.md).
No separate npm command or local Node installation is needed for Docker builds.

## 20) Deployment workflow

The installer uses an ordered step workflow. The sequence is fixed; optional
steps use predicates and local/remote pairing follows the selected installation
layout. There is no state-machine library, arbitrary step routing, or persisted
wizard cursor.

Responsibilities:

- `scripts/deploy.py` is the public command parser and dispatcher. It converts
  install and deployment options to immutable `InstallRequest` and
  `DeploymentRequest` values. It has no Compose-only preparation path.
- `scripts/installer.py` supplies Native prerequisite and registration operations.
  `scripts/deployment/docker_operations.py` supplies Docker configuration,
  rendering, image, resource, and service operations shared with lifecycle commands.
  Install and start hand typed requests to `docker_operations.execute`; neither
  constructs and reparses another command line. Internal modules do not import
  the public command entry point.
- `scripts/deployment/swarm_credentials.py` generates fresh credentials directly
  into Swarm secrets. Plaintext credential import and application Compose
  takeover have been removed. Native pairing and gateway maintenance follow protocol 3.

- `scripts/deployment/install_workflow.py` owns the installation interview, early
  Docker/Swarm readiness, local Native discovery or remote token input,
  prerequisite checks, existing-pairing observation, and local token export.
- `scripts/deployment/deploy_workflow.py` owns the shared setup/update/repair order:
  configuration and approval; saved choices; pairing recovery and processing
  choices; trust; rendering; Swarm infrastructure and credentials; images and GPU
  checks; resources; service-change approval; database migration; pairing;
  optional monitoring; providers; consumers; application services; verification;
  successful-state recording and cleanup.
- `scripts/deployment/workflow.py` runs the declared steps, evaluates pure
  apply/skip/defer decisions, records step outcomes, and annotates failures with
  the step and remediation. `ConsoleUI` is the input boundary for the interview,
  device/concurrency choices, engine selection, and safety confirmations.

Requests, mutable choices, and observed facts have separate roles. Saved settings
are desired configuration, not evidence that Docker, pairing, or services are
healthy. The workflow rechecks those conditions on every run. Low-level resource
operations retain their existing checks and verification, including Swarm
reinspection after initialization and readiness gates between dependent services.
An unchanged service definition still requires live service and Native checks;
missing or scaled services trigger convergence.

Both preview commands use their execution step declarations. `install --plan`
does not probe either machine; `plan` renders the non-secret stack preview.
Steps requiring live observations or preparation are reported as deferred.
Preview does not initialize Swarm, issue/redeem tokens, pull/build images, change
settings, or provision resources. The stack preview JSON is the only generated
deployment artifact permitted by `plan`.

Existing deployment state, resource identities, job fingerprints, and pairing
recovery journals remain the restart mechanism. A rerun observes and converges
resources rather than trusting a completed-step list. Cancelling before preparation
leaves that deployment preparation unapplied; cancelling at cutover retains
prepared images/resources. A failure does not claim to undo earlier Swarm setup,
token export, or resource preparation. Cleanup follows successful end-to-end
verification. No automatic rollback is added.

To add a step, place its operation in the appropriate workflow, declare its
position and conditional predicate in `steps()`, and mark mutating actions.
Defer preview decisions that require unavailable observations. Keep predicates
free of I/O; implement observation, prompts, application, and verification in
the operation or an existing resource helper. Add scenario coverage for its
applicable/skipped paths, failure gate, rerun, and preview behavior. Do not add a
second descriptive plan that can diverge from execution.

Workflow tests use fake Docker/Native operations. Existing engine, pairing, GPU,
concurrency, job, and lifecycle tests cover the lower-level checks. A live
one-machine and two-machine deployment remains the acceptance test for a release;
unit tests do not establish customer-environment connectivity.
