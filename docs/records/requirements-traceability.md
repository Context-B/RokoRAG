# Requirements Traceability Matrix

Reviewed against the repository on **2026-09-14**. This supersedes the old
Temporal implementation descriptions. Status describes implementation, not a
claim of production acceptance. No live deployment or benchmark was rerun for
this documentation review.

Current architecture: [architecture.md](../develop/architecture.md). Operational UI behavior:
[watched-folders.md](../configure/watched-folders.md). Historical RabbitMQ
acceptance: [rabbitmq-validation.md](validation/rabbitmq-validation.md). Release obligations:
[compliance.md](../release/compliance.md).

## Functional and non-functional requirements

| ID | Requirement | Status | Priority | Current evidence | Remaining work / limits |
|---|---|---|---|---|---|
| FR-001 | Crawl a file system and index files into a vector database | Implemented | High | Native scan → confirmed RabbitMQ tasks → parsing/embedding → pgvector. | Enterprise discovery and sustained acceptance remain FIND-010. |
| FR-002 | Read active watched-folder scope from the database | In Progress | High | Database-backed scopes and immutable per-run folder/rule snapshots. | Configuration audit/versioning and changes during reconciliation. |
| FR-003 | Apply independent include and exclude glob patterns to each watched folder | In Progress | High | Independent include/exclude rules; deepest configured folder owns a path. | Integration coverage for changes during active reconciliation and future events. |
| FR-004 | Support indexing the entire dataset | Implemented | High | Durable bulk jobs, scan queue, direct file publication, receipts and deletion reconciliation. | 10,000-file native throughput acceptance outstanding. |
| FR-005 | Support indexing a single configured watched folder | Implemented | High | Per-folder Sync, Full re-index, schedules and cancellation on Indexing. | Continue source/folder scope acceptance coverage. |
| FR-006 | Process incremental changes for create/update/delete | In Progress | High | File runner supports create/update/delete tasks; scans produce current work. | Automatic Native Agent event producer is not enabled. |
| FR-007 | Remove files from index when deleted from filesystem | Implemented | High | Successful scan and consumer drain permit scoped, existence-checked deletions. | Automatic watcher deletes await event integration. |
| FR-008 | Process changes through durable asynchronous work | Implemented | High | RabbitMQ durable queues, publisher confirms, manual acknowledgements, receipts. | No Temporal or database execution scheduler. |
| FR-009 | Retry failed asynchronous work a configurable number of times | In Progress | High | Scan retry settings configurable; bounded file retry budget; per-folder cross-Sync retry policy. | File runner three-failure budget is still hard-coded; expose configuration and complete failure classification. |
| FR-010 | Surface exhausted failures for operations | Implemented | High | Retry exhaustion logged; job results and bounded issue details visible in Console. | Validate remaining production failure scenarios. |
| FR-011 | Index text files | Implemented | High | Bounded plain-text reader; parser and runner tests. | Retain required-format regression tests. |
| FR-012 | Index PDF files | Implemented | High | Docling PDF parsing, hierarchical chunking and configurable OCR. | Large scanned-PDF memory/disk/kill acceptance remains. |
| FR-013 | Index DOCX files | Implemented | High | DOCX routes to Docling. | Retain required-format regression tests. |
| FR-014 | Index PPTX files | Implemented | High | PPTX routes to Docling. | Retain required-format regression tests. |
| FR-015 | Add new file-type filters later without redesign | In Progress | High | Config-backed extension routes; Console can insert supported include patterns. | New parser implementations require code; runtime catalog administration is not complete. |
| FR-016 | Apply a context parser after indexing | Not Started | Medium | Post-index context processing is not implemented. | Define enrichment stages. |
| FR-017 | Support specialized context parsing by file classification | Not Started | Medium | Classification-specific context processing is not implemented. | Define classification and parser selection. |
| FR-018 | Add new context parsers later without redesign | In Progress | High | Parser service/routing boundaries exist. | Context-enrichment extension contract remains. |
| FR-019 | Administration console for configuration settings | In Progress | High | Separate Watched Folders, Indexing, model management and diagnostics pages. | Remaining parser administration and production browser/security acceptance. |
| FR-020 | Administration console dashboard statistics | In Progress | High | Live indexing totals and queue throughput exist; Dashboard is mainly navigation. | Capacity totals, historical throughput and dashboard statistics. |
| FR-021 | Show indexed-file totals by watched folder and file extension | In Progress | High | Durable folder/extension counts; targeted status/count updates preserve DOM. | Moves, exclusions and configuration-change freshness acceptance. |
| FR-022 | Show processing backlog for indexing | Implemented | High | RabbitMQ waiting/in-flight counts, throughput/minute and pipeline-limited live rows. | Throughput is acknowledgements, not only successfully indexed files. |
| FR-023 | Show encountered errors | Implemented | High | Per-folder issues, failed-only emphasis, persistent issue panel and live counters. | Extend to future background operations. |
| FR-024 | Store embedding model selection and require corpus re-embedding on incompatible changes | Implemented | High | Local FastEmbed and cloud Bifrost changes stage embeddings from stored chunks; the active index switches atomically after the durable rebuild completes. | Parsing is not repeated; failed jobs retain the previous index and can resume or cancel. |
| FR-025 | Store parser model selection | In Progress | High | Docling/OCR options available as runtime deployment configuration. | Console parser/model administration and ASR model/language selection. |
| FR-026 | Store auth keys for model engines | In Progress | High | Bifrost model API accepts provider credentials. | Remaining parser/general-engine administration and release review. |
| FR-027 | Store model engine URL | In Progress | High | Bifrost model API persists provider base URLs. | Remaining parser/general-engine URL workflows. |
| FR-028 | Discover filesystem changes through a replaceable monitoring service | In Progress | High | Authenticated Native Agent owns filesystem access and explicit scans. | Design and enable event delivery. |
| FR-029 | Provide a default native Windows file-change monitor | In Progress | High | Native access boundary exists; application does not consume automatic changes. | Authenticated event producer, ordering and reconnection recovery. |
| FR-030 | Support non-event-driven discovery for storage where native watchers are unsuitable | In Progress | High | Manual and scheduled Sync provide non-event discovery. | Enterprise NAS/vendor journals and partitioned inventory remain research. |
| FR-031 | Reconcile changes after monitor overflow, lost state, or unavailable delete events | In Progress | High | Scan checkpoints and fail-closed deletion gate; scheduled Sync available. | Monitor overflow/startup/sequence uncertainty recovery. |
| FR-032 | Avoid unnecessary parsing and embedding through staged content-change detection | Implemented | High | Metadata then SHA-256; forced re-index bypasses skip checks. | Preserve stable-read checks and retry policy interaction. |
| FR-033 | Keep directory enumeration in the indexer rather than filesystem watchers | In Progress | High | Application requests native traversal and owns indexing/reconciliation policy. | Future watcher events must not recursively enumerate descendants. |
| FR-034 | Preserve indexed content when files are moved without changing content | In Progress | High | Current scan path maintains file content identity. | Do not claim automatic move reuse: integrate and verify it with native event delivery. |
| FR-035 | Provide enterprise single sign-on across all human-facing application and operational services | In Progress | Critical | Keycloak, native OIDC and gateway authentication boundaries implemented. | Role denial, coordinated logout, bypass prevention and recovery acceptance. |
| FR-036 | Provide a secure first-install identity setup experience | In Progress | Critical | First-install identity setup and Native pairing implemented. | Production bootstrap cleanup and local recovery verification. |
| FR-037 | Provide a Console checker for determining whether a file is present in the index | Implemented | High | Index Checker searches filename/path metadata. | Not a semantic similarity-search API. |
| FR-038 | Manage multiple watched folders and inspect their index coverage on a dedicated Console page | In Progress | High | Dedicated folder configuration and per-folder indexing sections implemented. | Remaining storage adapters and configuration-concurrency acceptance. |
| FR-039 | Native Windows service lifecycle | Implemented; live acceptance pending | Critical | Setup installs, updates and repairs the service, account, firewall and readiness checks. | Clean-machine, reboot and recovery acceptance remains required. |
| FR-040 | Trim search results with Windows file authorization for the requesting user's SID | In Progress | Critical | The Docker query backend retrieves candidates and sends the caller token, provider, and source-relative paths through the shared application gateway to Native `FileAuthorization.AuthorizeChatBatch`. Native resolves the SID and evaluates access internally, returning correlated decisions without the SID. Docker assembles results only for explicit `ALLOW` decisions; missing, denied, and indeterminate decisions fail closed. | Complete live acceptance through the configured MCP endpoint with allowed, denied, missing and indeterminate paths; retain the SID-only evaluation limitations documented by the Native Agent. |
| FR-041 | Batch document chunks for cloud and local embedding | In Progress | High | Embedding profiles now store a validated 1–256 chunk request limit with defaults of 64 cloud / 8 local, configurable on the Console Embeddings tab. The worker batches both FastEmbed and Bifrost requests, preserves response order, validates vector counts and dimensions, bounds batches by the pipeline memory limit, flushes useful parser output before partial failures, and retries local-capacity saturation without consuming the job retry budget. | Add adaptive splitting when a provider rejects an otherwise memory-safe batch, expose effective batch size and request timing in progress diagnostics, and complete live acceptance against representative local and cloud models. |
| FR-042 | Configure Native chat access-token lifetime through the Console | Not Started | High | The Native Agent currently issues one-hour access tokens from a compile-time setting while refresh tokens have no fixed expiration and consent remains revocable. | Add a validated advanced Console setting with a safe default and bounded range; apply it through the paired Native controller without exposing signing material; distinguish access-token, refresh-token and consent lifetimes in the UI; define whether changes affect only newly issued tokens; preserve immediate revocation checks; and cover configuration persistence, restart and OAuth `expires_in` acceptance. |
| FR-043 | Measure and bound MCP retrieval context sent to chat clients | Not Started | High | RokoRAG currently allows up to 32,000 characters per search response, and a chat client may issue several searches for one question; current logs show request completion but not safe result-size and timing metrics. | Record privacy-safe timings for query embedding, retrieval, Native authorization and response assembly plus result count and character size; add validated Console controls for result and context budgets; reduce duplicate or overlapping excerpts; preserve useful citations; expose truncation clearly; and run acceptance tests that separate tool latency, context transfer and downstream model generation time. |
| FR-044 | Route local Ollama inference through Bifrost | Needs Research | High | The Console already supports credential-free local OpenAI-compatible sources, and the Bifrost adapter can supply a configured endpoint, but Ollama compatibility has not been validated. | Compare Bifrost's Ollama provider with Ollama's OpenAI-compatible API; support Console configuration and model discovery; establish container-to-host or remote-server connectivity without assuming localhost; validate chat, streaming, embeddings, tool calling, timeouts and model capability reporting; document TLS/authentication and enterprise network requirements; and measure end-to-end iterative RAG latency against cloud inference. |
| FR-045 | Recover Native Agent runtime configuration automatically after a service or host restart | Implemented | Critical | Native retains an authenticated boot-specific configuration request; RokoRAG reuses existing roots/chat pushes and trust refresh, retries outages, and verifies acknowledgement. Scans wait for hydration and Console exposes recovery status. 120 targeted RokoRAG and 123 Native tests pass. [Evidence and acceptance checklist](validation/native-restart-acceptance.md). | Deploy both apps and validate Native-only, RokoRAG-only, simultaneous restart, network interruption and repeated idempotent recovery. Windows service and host reboot acceptance remain outstanding. |
| FR-046 | Install RokoRAG and Native on one Windows PC through a guided Windows installer | In Progress | High | On 2026-11-30 the tester reported a successful installation on a clean Windows VM using the [Windows evaluation installer](../../server/deployment/windows-installer/README.md). | Record the bundle version and confirm the terminal-free workflow, trusted Console sign-in, authorized document retrieval, and denial of access outside Native’s permissions. See [Windows installer acceptance checks](windows-installer-requirements.md#acceptance-checks). |
| FR-047 | Configure trusted HTTPS during Windows setup | In Progress | High | Simple generates a certificate for the chosen address. Advanced validates a supplied PEM or PFX and supports certificate replacement from Control. Setup requests approval before adding trust for the current Windows user. | Verify browser trust on a clean Windows account for both modes. Exercise replacement of the certificate and recovery of the previous settings after a startup failure. See [Windows installer requirements](windows-installer-requirements.md). |
| NFR-001 | Implementation language is Python | Implemented | High | Python 3.13 application; native host service is separate. | - |
| NFR-002 | Database is PostgreSQL with pgVector | In Progress | High | PostgreSQL/pgvector persistence and migration chain implemented. | HNSW and the search API are implemented; representative query-capacity evidence remains deployment-specific. |
| NFR-003 | Video parsing uses ffmpeg | Not Started | Medium | Video enrichment pipeline not implemented. | Define ffmpeg/frame processing. |
| NFR-004 | UI front end supports administration console | Implemented | Medium | Console with HTMX, server templates and build-time Tailwind CSS. | Broader browser acceptance and remaining browser asset vendoring. |
| NFR-005 | Implementation will proceed in successive sweeps | In Progress | High | Incremental implementation with documented validation. | Keep evidence and current architecture aligned. |
| NFR-006 | Change discovery must scale to petabyte-scale storage without assuming a single recursive watcher or full namespace walk | Needs Research | High | Bounded native scan consumer and durable checkpoints implemented. | Petabyte-scale partitioning/vendor discovery and capacity validation. |
| NFR-007 | Production resilience uses tested backup and recovery rather than a highly available cluster | Not Started | High | Single-node recovery is the agreed production model. | Off-host backup, bare-host restore, identity and broker recovery drills. |
| NFR-008 | Expose PostgreSQL memory and connection tuning | In Progress | High | WSLC Setup persists a PostgreSQL memory budget, enforces the container limit, and derives buffer, planner and work-memory settings. Independent connection tuning, Linux deployment controls and container reservations remain open. | Expose persisted administrator-configurable `shared_buffers`, `work_mem`, `maintenance_work_mem`, `effective_cache_size`, `max_connections`, and PostgreSQL container memory limit and reservation. Validate units and ranges and document defaults. Explain shared cache allocation, per-operation and concurrent-worker memory consumption, the non-allocating planner estimate `effective_cache_size`, and connection-related memory demand. Clearly identify configuration reload versus PostgreSQL restart requirements. Provide sizing guidance for hosts shared with parsing and embedding services, allowing for total database usage rather than only `shared_buffers`. Acceptance must verify that settings take effect, survive container replacement, and preserve database data. |
| NFR-009 | Queue interactive searches ahead of background indexing | Not Started | High | On ubrr at 2026-11-04 05:48:49 UTC, six simultaneous searches with two FastEmbed execution slots produced four immediate 503 responses during query embedding, before database searching began. Search and indexing share execution capacity, but FastEmbed has no waiting queue. Indexing recognizes capacity contention and retries; searches currently fail. | Add a short, separate search queue with configurable capacity and maximum wait, feeding the existing shared embedding workers and model instance. Waiting searches take the next available slot ahead of indexing; running indexing batches finish normally. Keep indexing pending through its existing durable processing flow without consuming its failure budget or marking documents failed for capacity contention. For search congestion, return a clear, retryable 503 with retry guidance only when the search queue is full or its maximum wait expires. Expose search queue depth, wait times and overload rejections. Acceptance: six simultaneous searches succeed with two execution slots when capacity becomes available within the wait limit; waiting searches precede pending indexing; indexing resumes when searches drain; sustained overload remains bounded and produces actionable feedback. Select queue-size and wait-time defaults during implementation planning. |
| FUT-001 | Process images encountered inside supported documents | In Progress | Medium | Docling extracts supported embedded-image text via OCR. | General image enrichment remains separate. |
| FUT-002 | Use a vision-aware model to read text in images | In Progress | Medium | Configurable OCR, including GPU execution, implemented. | Broader vision-model behavior is not implied by OCR. |
| FUT-003 | Use a vision-aware model to describe image content | Deferred | Medium | Semantic image descriptions not implemented. | - |
| FUT-004 | Process video by extracting 3 to 5 frames and describing content | Deferred | Medium | Video frame descriptions not implemented. | - |

## Current architectural decisions

These retained IDs describe the current choices; old execution-engine choices
are superseded, not requirements to preserve replay or unfinished work.

| IDs | Current decision |
|---|---|
| AR-001 | Single-node Docker Swarm deployment through scripts/deploy.py; tested backup/recovery remains required. |
| AR-002 | Python 3.13 application runtime. |
| AR-003, AR-007, AR-019, AR-030 | RabbitMQ durable filename queues and scan queue; one runner sequences stages per delivery. No file/tile workflows, intermediate broker outputs, or PostgreSQL task scheduler. |
| AR-004 | Docling parsing/OCR with hierarchical chunking; bounded readers for supported text formats. |
| AR-005, AR-020, AR-021, AR-022 | Local FastEmbed or cloud Bifrost embedding route; independent compute services, runtime catalog/configuration and model caches. |
| AR-006, AR-009 | PostgreSQL service-owned schemas and dbmate migrations; pgvector stores chunks. RabbitMQ owns its own durable queue storage. No current Temporal databases required. |
| AR-008 | Operator runtime configuration supplied through deployment settings and Docker configs; parser/ASR administration still incomplete. |
| AR-010 | Keycloak reference OIDC issuer; gateway protection where native SSO is unavailable; explicit development no-auth mode. |
| AR-011, AR-025 | SigNoz for operational logs; Console for durable job totals; RabbitMQ queue metrics for backlog. |
| AR-012, AR-013 | Published ports and service defaults are deployment-configurable; current Swarm settings supersede old Compose-only instructions. |
| AR-014 | PostgreSQL `ai` records own model metadata; Bifrost routing state is container-local SQLite. Provider keys remain in Native. |
| AR-015 | Saved deployment settings, versioned Docker configs and Swarm secrets replace the former env-file-centered deployment baseline. |
| AR-016, AR-017, AR-018 | Database-backed crawl scopes and independent rules; config-backed parser routes behind data-service interfaces. |
| AR-023, AR-028 | Automatic authenticated native event delivery remains unimplemented; manual and scheduled scans are active. |
| AR-024 | ClickHouse Keeper coordinates telemetry storage; backup/recovery is a separate obligation. |
| AR-026 | Metadata then SHA-256 change detection; full re-index bypasses skips. |
| AR-027 | Traversal plus confirmed publication and committed observations gates deletion; parsing/indexing need not finish first. |
| AR-029 | Verified move reuse must be integrated and validated with the future event producer; do not claim it from scan support alone. |
| AR-031 | Most-specific configured folder owns the path; nested and disabled boundaries remain independent. |
| AR-032 | Traefik shared navigation and authentication for human-facing service UIs. |
| AR-033, AR-035 | Native Agent owns host access/secret custody; PostgreSQL owns desired source configuration; no application execution engine in the Agent. |
| AR-034 | Protocol 3 application authentication through one Envoy gateway, host certificate maintenance and native-configuration-worker synchronization. No per-service identity segregation; production recovery and denial scenarios need acceptance. |

## Current findings and acceptance backlog

| ID | Status | Remaining work / evidence |
|---|---|---|
| FIND-001 | In Progress | RabbitMQ scan tests cover safe deletion gating and selected scopes. Retain integration checks for source replacement and configuration changes during reconciliation. |
| FIND-002, FIND-005, FIND-008 | Historical baseline | Previous dependency/deployment findings are not instructions to restore Temporal. Validate current dependencies and migrations on each release. |
| FIND-003 | Implemented; acceptance remaining | Scan queue, checkpoint, independent observations and atomic completion receipts implemented. Sustained 10,000-file native acceptance remains outstanding. |
| FIND-004 | In Progress | Supported-format pipeline exercised; add representative large OCR documents and parser-kill RAM/disk/recovery evidence. |
| FIND-006 | In Progress | Current tests cover RabbitMQ, scan failures, receipts, cancellation, schedules, retries, Console and deployment. Historical test totals are dated evidence, not current suite counts. |
| FIND-007 | In Progress | Enterprise identity, Native trust rotation, denial/bypass scenarios, bootstrap cleanup, and full backup/restore acceptance. Do not retain obsolete Temporal security tasks. |
| FIND-009 | Open | Representative query-performance acceptance; the search API and HNSW/exact strategy are implemented. |
| FIND-010 | Open | Enterprise NAS discovery strategy and sustained scale/recovery measurements. Existing checkpoints/backpressure are implemented, not missing. |
| FIND-011 | In Progress | Remaining parser administration, configuration audit/concurrency, storage adapters and ownership-change acceptance. |
| FIND-012 | Open | Authenticated native event delivery with stable IDs, ordering, uncertainty recovery and verified move handling. |
| FIND-013 | In Progress | Scan retry configuration and cross-Sync retry policy implemented. File delivery failure budget remains hard-coded at three; complete error classification and configuration. |
| FIND-014 | In Progress | Live queue/job visibility implemented. Remaining dashboard history/capacity/freshness semantics and correlated operations navigation. |
| FIND-015 | Implemented | Metadata/hash identity and forced bypass remain in the file runner path; keep regression coverage. |
| FIND-016 | In Progress | Docker-config OCR options implemented. Remaining parser/ASR model/language administration and artifact-cache acceptance. |
| FIND-017 | Open | Native Windows service lifecycle is implemented. Live acceptance must cover a clean machine, an existing compatible installation, an upgrade that preserves protected state, repair of a stopped or unhealthy service, insufficient privileges, partial-install rollback, and the Native-host stage of a two-machine deployment. |

## Additional completed changes

- GPU selection and driver checks; CPU/GPU FastEmbed image selection.
- Configured pipelines and independent parser/embedding capacity, split across
  replicas with at most four configured processors each.
- Scheduled Sync with short-interval warning and per-folder retry policy.
- Per-folder cancellation, completed-counter clearing and separate No Text counts.
- Separate Indexing/Watched Folders pages; in-place status updates and build-time CSS.

## Validation still required

The recorded real native scan processed **2,247 files in 3.525 seconds (637.49/s)**
with RabbitMQ confirms and PostgreSQL observations. This does not satisfy the
required **10,000 small files at sustained ≥200/s** acceptance test. Later GPU
indexing comparisons measure another workload and do not replace that test.
Large scanned-document limits and conversion interruption tests also remain open.
See rabbitmq-validation.md for dated hardware and service settings.

## Maintenance

Keep stable requirement/finding IDs when updating this matrix. Record implementation
and acceptance separately. Do not revive superseded dispatcher, replay, cutover,
or database-handoff requirements. Release checklists remain in compliance.md.
