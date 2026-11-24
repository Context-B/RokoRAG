# Deployment Project

> Current Native trust model: protocol 3 pairs one Docker application through one
> shared gateway. Use [Getting started](../../docs/install/install.md) and
> [Native pairing](../../docs/operate/native-pairing.md) for setup and recovery. Earlier
> per-service SPIRE and file-token designs are superseded.

This document is part of the customer deliverable set and describes the Docker-based runtime topology for the RokoRAG system.

The current service and embedding-flow diagram is maintained in
[Architecture](../../docs/develop/architecture.md#current-architecture-diagram).

The implemented [Swarm installation and update workflow](swarm/README.md)
uses saved non-secret configuration, Swarm secrets/configs, cached builds, and
targeted service updates. Its current scope and remaining native-installer work
are described there; the sections below include design notes and service references.

## Intended deployment flow

The first executable part of this flow is available through `scripts/deploy.py install`.
Installation selects the saved WSL deployment settings when present, matching
`update`; otherwise it uses the repository development settings. It shows the
selected stack and Docker context before checking prerequisites. An administrator
only needs `--config` when deliberately choosing a different deployment:

```powershell
# Install here; first choose where the Native Agent runs
uv run python scripts/deploy.py

# Review the steps without probing or changing either machine
uv run python scripts/deploy.py install --layout one-machine --plan
uv run python scripts/deploy.py install --layout two-machine --plan
uv run python scripts/deploy.py install --pairing-token deployment.rokorag-pairing-token --plan
```

Installation targets the Application Stack on the current machine. It first asks
where the Native Agent runs: **On this machine** or **On another machine**.
The local choice discovers the Native Service executable in the registered Windows
service (including a stopped service), running process, or PATH; `--native-app PATH`
overrides discovery. The remote choice shows the Windows pairing-token export
command and asks for the transferred file's path, without local Native discovery.
Quoted paths and spaces are accepted, and invalid interactive input can be corrected.
Supplying `--pairing-token PATH` skips both questions. `--layout one-machine`
selects local Native; `--layout two-machine` selects remote Native and prompts
for the file. Noninteractive remote installation requires `--pairing-token PATH`.
An invalid command-line file is an error rather than a fallback to local discovery.
`--plan` shows the flow without probing and permits a remote plan without a file.
Explicit `--layout two-machine --role native` retains the legacy Windows export
flow; new installations should use the Native Agent's `scripts/create-pairing-token.ps1`.

After selecting the machine layout, prerequisite checks run immediately without a
Continue prompt. Under **Checking prerequisites**, each result is numbered as the
check finishes, starting with the local installation account. Failed checks are
reported in place; the command does not repeat a preview list or the failure details.
The command checks directory access, detects the
native development process/Windows service on the native side, and queries the
selected Docker engine on the Docker side. `--native-app PATH` identifies a native
executable explicitly; `--native-runtime windows-service` selects service-specific
prerequisites. No machine role's permissions are assumed to apply on the other.

On the native machine, preflight also calls the local HTTPS readiness API at
`https://localhost:7443/management/health/ready`, with a five-second request timeout.
Success means the API responds and its state repository is healthy; it does not
establish version compatibility, pairing, or source permissions. Use
`--native-management-url https://localhost:PORT` for a different management port.
The installer obtains the Agent's public certificate automatically through the
local Windows pipe `RokoRAG.Agent.Identity.<process-id>`. It verifies that the
management listener belongs to the selected executable and either the current
development account or the registered `RokoRAGNativeAgent` Windows service. Windows
must report that the pipe belongs to that same process. The public certificate
then supplies private TLS trust, with an exact SHA-256 certificate check before
any HTTP request. No OS trust-store installation or certificate-path option is
required. A stopped service,
unhealthy response, certificate failure, or missing readiness endpoint is reported
as a blocker. Older Native Service builds need rebuilding and restarting to expose
this endpoint. The Application Stack machine does not run this local probe in step 2.

This bootstrap trusts the selected installed Agent code and its Windows account;
it does not attest executable integrity or protect a compromised Agent/account.
It reads public identity directly from the verified process rather than trusting
a discovered certificate file. The pipe denies network users and lets other local
authenticated accounts read only public metadata. Proxying, redirects, and
accepting an arbitrary certificate from the network are disabled. Local discovery
and readiness checks do not issue or save a registration package.

Prerequisite 6 calls `GET /management/deployment/capabilities` on the same local
HTTPS listener. It checks the Agent identity, release metadata, deployment protocol
version (currently `1`), and the `registration-v1` capability. Compatibility is
defined by the protocol and capabilities; the release identifies the running build.
A missing endpoint requires a Native Agent rebuild/restart. Invalid metadata,
incompatible protocols, and missing registration support are reported as blockers.
The updated Agent advertises protocol 1 and `registration-v1` after its durable
registration state initializes. Rebuild and restart the Agent to expose this capability.
This read-only metadata endpoint neither grants administrator privileges nor pairs
the application stack.

Prerequisite 7 verifies authorized access to the local Native storage API by listing
source configuration. An empty source list is a valid initial installation state:
`Native storage API: available. No sources configured; add sources in the RokoRAG console after installation.`
Existing source failures do not block installation. Source configuration, access
checks, and activation belong in the RokoRAG console after installation. The native
provider implements the following behavior for those explicit operations:

- Listing sources returns configuration without accessing storage. An explicit
  probe checks access and returns its result and timestamp. The Agent does not
  cache completed probe results; clients may cache them for their own purposes.
- Only one probe per source may remain outstanding. Concurrent requests for the
  same source share it; different sources can be checked independently.
- Each caller waits up to five seconds. A timeout does not stop a synchronous
  Windows network call. The Agent retains the outstanding operation until it
  actually finishes, preventing repeated requests from accumulating blocked
  calls for that source. The next request after completion starts a fresh probe.
- Activation follows `Inactive -> Pending -> Active` or
  `Inactive -> Pending -> Failed`. Retrying follows `Failed -> Pending -> Active`
  or `Failed -> Pending -> Failed`. `Active` is recorded only after access and the
  required read-only checks succeed. A caller timeout leaves unfinished activation
  `Pending`; its later completion determines `Active` or `Failed`.
- Explicit deactivation moves to `Inactive` and prevents a late result from
  reactivating the source. A probe alone does not activate it. Existing removal
  tombstones remain separate from these operational states.

Probes must not write test files or require write access. Directory existence
alone is insufficient evidence of enumeration or file-content read access. The
implemented success criterion is directory enumeration (including an empty directory),
with evidence of the effective account and detected root resource kind. It does not
prove individual file-content readability. Stored-credential sources explicitly
remain unsupported. Saved `Pending` or `Active` sources become `Failed` at Agent
restart and require fresh activation; state schema 1 upgrades to schema 2 on write.

The installer does not probe, create, or activate sources. Unavailable or unauthorized
storage APIs and invalid API metadata still block prerequisite 7. The Agent advertises
`storage-probe-v1` for its provider. These local checks do not prove Docker-to-Agent
communication; authenticated connectivity must be verified from the Docker side
after pairing before declaring the systems connected. Console source-management
integration is described in [Native sources in Watched Folders](../../docs/configure/watched-folders.md).

Storage management now requires a process-lifetime bearer token obtained from the
Agent's protected `RokoRAG.Agent.StorageAccess.<pid>` Windows pipe. The installer checks
the pipe server's process identity, then sends the token only over certificate-pinned
local HTTPS. Run as the Agent account or an elevated local administrator; unrelated
local users cannot obtain this authority. The token is not saved or logged, and
changes on restart. The Native Agent repository documents the full contract in
`docs/storage-provider.md`.

**Development pairing and deployment are implemented.** After prerequisites pass,
`scripts/deploy.py install` invokes the Native Agent's runtime-account-or-administrator pipe, exports a
protected registration package, and coordinates the Docker-side initializer.
The [pairing initialization guide](../../docs/operate/pairing-initialization.md) describes commands,
identity storage, retries, and recovery. Windows service installation, native-derived
`DeploymentSecrets`, certificate renewal, and Native directory/content APIs
remain separate work. [Watched Folders source management](../../docs/configure/watched-folders.md)
now uses the saved controller pairing. This development profile uses existing/imported Swarm credentials
and supports a single Swarm node.

The initializer uses the existing RokoRAG image as a separate one-task job. It verifies
certificate-bound enrollment and saves the public pairing record before `scripts/deploy.py`
starts application replicas. PostgreSQL advisory locking and one immutable Swarm
controller secret coordinate retries. Normal service startup does not enroll.

`deploy.py install --pairing-token PATH` imports a native-first package on the Docker side. Validation
alone is not enrollment: completion requires authenticated Agent status, durable
pairing state, successful initialization, and deployment health checks. An expired
package is accepted for recovery of an already paired identity, never new enrollment.

The registration token lifetime is 30 minutes from issuance, allowing time
to transfer the package and handle installation delays. Tokens are single-use and
are consumed when pairing succeeds. Expiry prevents new pairing attempts; it does
not disconnect an already registered service. An expired package can be replaced
by generating a new one on the Native Agent. The Agent implements token issuance
and server-side enforcement; the initializer verifies status after enrollment.
This matches the enrollment-token lifetime used for Kibana in
[Elasticsearch's automatic security setup](https://www.elastic.co/docs/deploy-manage/security/self-auto-setup).

**Pairing design and commercial precedents**

The pairing scheme combines software-generated identities, an
administrator-transferred registration package, and mutual TLS after enrollment.
The package carries the expected Agent certificate fingerprint and a single-use
token valid for 30 minutes. The receiving service must verify the Agent against
that fingerprint before sending the token; enrollment must also authenticate and
record the receiving service's identity. Subsequent connections must match the
registered peer identities.

Commercial products document comparable patterns:

| Product | Documented behavior | Relevance to this design |
|---|---|---|
| [Octopus Deploy Server and Tentacle](https://octopus.com/docs/security/octopus-tentacle-communication) | Generate certificates during installation, register each other's thumbprints, and authenticate both peers over TLS. | Software-managed certificates and explicit peer trust without customer-managed certificate infrastructure. |
| [Elasticsearch and Kibana](https://www.elastic.co/docs/deploy-manage/security/self-auto-setup) | Automatically generate TLS material and enroll Kibana with a token valid for 30 minutes. | Automated security setup and a commercial precedent for our token lifetime. |
| [Tableau Server additional nodes](https://help.tableau.com/current/server/en-us/install_additional_nodes.htm) | Generate a bootstrap file on an existing node and supply it to another node's installer; temporary credentials are included by default. | An administrator-mediated file handoff during installation. Tableau's file also contains a master keystore; our proposed package does not copy private keys. |
| [Elastic Fleet agents](https://www.elastic.co/docs/reference/fleet/fleet-enrollment-tokens) | Enroll with a token, then receive a separate, limited-permission communication API key. Revoking enrollment tokens does not disconnect enrolled agents. | Separate initial enrollment authority from ongoing service credentials. Fleet tokens can be reused; our single-use policy is our own design choice. |

These are precedents for individual design choices, not identical protocols or
evidence that our implementation is complete. Initial trust depends on protecting
the registration package from substitution and its token from disclosure.
Certificate pinning must reject unexpected identities; renewal must authenticate
changes to the saved trust relationship.

[OAuth client credentials](https://auth0.com/docs/get-started/authentication-and-authorization-flow/client-credentials-flow)
is another established approach for ongoing machine-to-machine API access. It
requires previously provisioned client credentials and a trusted token endpoint;
it does not by itself establish initial trust between two new installations.
The Agent implements authenticated enrollment and peer-trust persistence on its
dedicated HTTPS pairing listener (default port 7446). Docker initializer integration is implemented; certificate renewal remains unimplemented. Pairing does not yet grant workload
API permissions or replace the existing gRPC gateway policy.

**Intended installation flow**

The intended administrator experience uses a single deploy app for both the
Docker stack and the Windows Native Agent. This is the agreed initial flow,
to be refined after practical use. It describes planned behavior; the current
`scripts/deploy.py` and [Native Agent development bootstrap](native-agent/README.md)
do not yet implement this complete installation workflow.

1. **Choose one machine or two machines.** A one-machine deployment hosts the
   Docker stack and Native Agent together. For two machines, identify whether
   the current machine will host the Docker stack or the Native Agent. When
   completing an existing deployment, import its registration file.
2. **Check local prerequisites and versions.** On the native side, detect the
   installed Native Agent and verify that its version is compatible with the
   deployment release. Offer installation or upgrade when required. On the
   Docker side, check the required Docker runtime and deployment prerequisites.
3. **Check local permissions.** Display the account performing installation
   and the account that will run the native service. Verify access to the
   installation and configuration directories, the rights needed to register
   and start the Windows service and configure its firewall rule, and Docker
   access on the container side. The runtime account does not require
   administrator membership. Its source access comes from its ordinary folder,
   share, and network permissions. Source-folder permissions are checked when
   sources are configured in the console, not as an installation prerequisite.
   Docker deployment likewise requires access to the selected Docker Engine and
   manager authority in the selected Swarm. RokoRAG does not independently require
   an elevated operating-system account for Docker. The Docker host may grant
   access through root, a local group or socket ACL, Docker Desktop, a remote
   context, or a rootless engine according to that installation's security model.
   Failed checks identify the operation, account, and corrective action.
4. **Install and configure the current machine.** For one machine, configure
   both components and their connection in this workflow. For two machines,
   configure the selected side, generate a registration file, and show exact
   instructions for running the same deploy app on the other machine with
   that file. The native installation is part of this workflow.
5. **Complete registration and verify.** The other machine imports the file,
   performs its own prerequisite and permission checks, installs and configures
   its component, and completes registration. Verify authenticated connectivity,
   compatible component versions, and Docker-to-Agent communication before reporting
   completion. The first side displays **Awaiting registration** until both
   sides successfully connect.
6. **Configure sources in the RokoRAG console.** Add sources and request activation.
   Show access failures and pending operations against the affected source; an
   installation may start with no configured sources.

For two machines, the two stages let administrators perform each machine's
installation using an account authorized on that machine. Permissions come from
the account executing each operation; they do not transfer through registration.
The running Native Agent uses its configured service account's permissions,
which may differ from those of the installer.

The registration file carries connection details and narrowly scoped,
short-lived enrollment information. It must not carry administrator credentials.
Its format and implemented enrollment sequence are described in [pairing initialization](../../docs/operate/pairing-initialization.md).

## Intended development workflow on Swarm

Development must support repeated updates throughout the day (including 40 or
more deployments) without repeating installation. The same deploy app provides
**setup**, **update**, and **repair** operations. These are planned operations,
not commands currently implemented by `scripts/deploy.py`; their CLI spelling remains
to be decided. The default development layout is one Windows workstation with
the Native Agent and a single-node Swarm. Two-machine development uses the same
saved-registration workflow after initial pairing.

### One-time setup

Run setup once for a development installation. It performs the installation
flow above, checks or initializes the selected Swarm, prepares persistent
volumes and image distribution, configures the Agent key source, registers the
deployment, provisions Swarm secrets and configs, applies initial migrations,
and starts the services. Existing Agent registrations, key sources, and data
must be detected and reused rather than silently replaced.

Save the installation identity, Docker context, stack name, machine roles,
Registration ID, source/build locations, image distribution settings, volume
names, public URLs, ports, and debugging preferences in a non-secret deployment
configuration. Subsequent updates use this saved configuration without asking
the developer to select the same options again. When multiple installations
exist, an explicit target or previously selected workspace target determines
which installation to update; never guess a different target.

Non-secret settings are saved in the Swarm configuration. Application credentials
are held in Swarm secrets; do not place credentials in settings JSON. In the target
recovery model, native source locations and other non-secret desired root settings
belong to the RokoRAG PostgreSQL configuration and are applied to the paired Agent.
Storage credentials and host runtime state remain in the Agent and OS credential
store. See [Native sources in Watched Folders](../../docs/configure/watched-folders.md#desired-root-configuration-and-recovery-design).

The deploy app renders the stack from saved settings. Docker documents that
[Compose `.env` substitution is not supported by `docker stack deploy`](https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/).
The new workflow must not require developers to source `.env.dev`, export
secrets into their shell, or manually edit generated stack files.

### Routine edit and update

After editing code, invoke the deploy app's update operation for the saved
installation, optionally selecting a service. A normal update is noninteractive:

1. Load the saved target and check Docker access, relevant compatibility, and
   required existing registration/config/secret metadata. Reuse provisioned
   secrets without rederiving them or requesting the passphrase. Missing or
   mismatched state produces a specific repair instruction before service
   mutation; it must not silently trigger pairing or rotate credentials.
2. Identify affected services from source, dependency, image, and configuration
   changes, including shared-code consumers. Build only needed images using
   the build cache, assign distinct image versions, and make them available to
   the nodes where those services can run. Unchanged images remain unchanged.
   The deploy app owns this build/distribution step because
   [Swarm stack deployment does not build images](https://docs.docker.com/engine/swarm/stack-deploy/).
3. Check migration state and apply only pending migrations required by the
   update, once and in the required order before dependent services change.
   An incompatible or destructive migration stops with an actionable message;
   routine updates must not reset databases or recreate their volumes.
4. Update affected service specifications and wait for their readiness checks
   with a bounded timeout. Do not tear down and recreate the stack. Leave
   unrelated services, existing registrations, secrets, and data volumes alone.
5. Report the services and image versions changed, readiness results, elapsed
   time, and the application URL. On failure, identify the failed service and
   expose useful diagnostics without secret values. A retry reuses completed
   work; do not claim completion merely because Swarm accepted the update.

For example, a Console-only code edit rebuilds and updates the Console, while
PostgreSQL, Keycloak, the Native Agent, and unrelated workers continue running.
A shared-library edit updates every affected consumer. An update with no
changes reports that the installation is current and restarts nothing.

Routine application updates require the developer's existing Docker access,
not a new elevation prompt, registration file, passphrase, or setup wizard.
Native installation, service-account changes, firewall changes, and an explicit
native upgrade may require host administrator rights. Check source access
through the running Agent: an IDE-launched Agent uses the developer's identity,
while an installed service uses its configured service identity. Save and show
which mode is active; successful IDE access does not validate service access.

### Debugging, restart, and repair

Preserve debugger attachment as an explicit development option in saved
configuration. The required baseline is cached image builds and targeted Swarm
service updates. The current Compose Watch/reload configuration is not the
Swarm implementation; optional automatic watching or source synchronization
needs a separate implementation and must not be required for ordinary updates.

After an ordinary Docker restart, reuse persisted Swarm and Agent state and
verify readiness without rerunning setup. If the chosen Swarm autolock policy
requires unlocking, report that prerequisite explicitly. Missing secrets,
expired bootstrap packages, lost registration, and incompatible native versions
belong to an explicit repair or upgrade path. Repair rechecks only the affected
prerequisites and preserves working state. Data reset and credential rotation
are separate explicit actions, never side effects of update or repair.

Acceptance criteria for the development workflow:

- Repeated code updates reuse configuration, registration, and secret versions
  without interactive questions or full-stack restarts.
- Console-only updates leave unrelated service tasks running; shared-code
  updates include all affected consumers; unchanged updates restart nothing.
- Failed builds leave running services intact. Failed deployments report the
  affected service, and retry does not recreate installation state or data.
- Update output exposes time spent building, distributing images, migrating,
  and waiting for readiness so friction can be measured and improved. A numeric
  latency target will be set after measurement; no fixed duration is promised.

## Current deployment setup

Application services run in Docker Swarm. Use the release bundle setup script
and saved JSON settings; see [Swarm deployment](swarm/README.md). Native access uses
the shared application gateway and protocol 3 pairing.

## Operational logs with SigNoz

Set `observability` to `true` in `deployment/swarm/development.json`, then update the deployment:

```powershell
uv run python scripts/deploy.py update
```

Add `--rebuild` to force rebuilding all local application images. The
SigNoz UI is available to RokoRAG administrators through the authenticated
Traefik route at `http://localhost:18040`; no separate SigNoz login or setup
screen is required. In Logs Explorer, filter on
`service.namespace = rokorag`, then narrow by `service.name` or
`container.name`.

The application containers send stdout and stderr to the collector through the
Docker Fluentd logging driver. Delivery is asynchronous, so an unavailable
collector does not prevent an application container from starting. The collector
adds consistent service, container, host, runtime, environment, and namespace
metadata before storing logs in ClickHouse. Services should therefore write
structured or plain operational messages to stdout/stderr rather than private log
files.

Bulk-index item failures are retained in PostgreSQL for durable job state and
resume behavior. The console displays a fixed sample of at most 50 failures.
Every final failed item also emits a structured `bulk_index_item_failed` error
record containing its bulk job ID, Workflow/run identity, item ID, operation,
file path, and error. Use the console's SigNoz link and search for the bulk job ID
when a job has more failures than the sample.

Docling client logs contain compact request and completion summaries only. Raw
converted-document responses and extracted text are not written to operational
logs: pretty-printed payloads become many unrelated Docker log events and can
also expose indexed document content. The thin Docling image customization also
formats Python warnings as one compact `WARNING` record, preventing the warning
and its source-code excerpt from appearing as unrelated SigNoz events.

The collector maps records onto the OpenTelemetry log data model:

| Field | Source |
|---|---|
| `timestamp` | Docker Fluent event time; this is when the container emitted the record |
| `observed_timestamp` | Time the collector observed the record |
| `severity_text` / `severity_number` | Parsed and normalized OpenTelemetry severity |
| `service.name` | Docker container name/tag |
| `container.name` / `container.id` | Docker Fluent metadata |
| `log.iostream` | Docker `stdout` or `stderr` stream; it is not treated as severity |

Examples for Logs Explorer:

```text
service.namespace = rokorag AND severity_text = ERROR
service.name = rokorag-indexing-worker-1 AND severity_number >= 13
```

The Swarm deployment provisions observability services and their required volumes.

Keeper coordination metadata and ClickHouse telemetry data live in the external
Docker volumes configured by `SIGNOZ_KEEPER_VOLUME_NAME` and
`SIGNOZ_CLICKHOUSE_VOLUME_NAME`. Create both volumes before the first startup,
then preserve, back up, move, and restore them together. Stack removal retains
these data volumes. Windows host bind mounts are not supported for ClickHouse data
because case-sensitive filenames in its data directory can collide on NTFS. The
collector also accepts OTLP gRPC at `localhost:18041` and OTLP HTTP at
`localhost:18042` for future application traces, metrics, or structured log
exporters.

The supported topology uses a separate single-node ClickHouse Keeper for
replicated-table coordination. It is intentionally not highly available: this
RAG deployment accepts observability downtime during node recovery and relies on
tested backup and restoration of Keeper and ClickHouse as one consistent unit.
A multi-node Keeper quorum remains an optional future availability profile, not
a production prerequisite.

## Dependency and image updates

Treat dependency updates as an explicit maintenance change:

### Traefik and Docker Engine API compatibility

Traefik must use a Docker client API version accepted by the Docker Engine. Docker
Engine upgrades can raise the minimum supported API and leave Traefik running while
its Docker provider repeatedly fails, so container state alone is insufficient.
After either component changes, verify the Traefik health check, inspect its logs for
Docker-provider errors, and confirm that the dashboard API can enumerate the Docker
provider configuration. Keep Traefik on a tested, digest-pinned release rather than
forcing `DOCKER_API_VERSION`, which disables API-version negotiation.

### PostgreSQL collation-version changes

A reused PostgreSQL volume can retain a database collation version from the
operating-system libraries in an older image. Do not clear a collation mismatch
with `ALTER DATABASE ... REFRESH COLLATION VERSION` alone: rebuild the affected
database indexes first, because a changed collation can invalidate their stored
sort order.

For each affected development database, run `reindexdb`, then refresh its recorded
version from a connection to another database:

```powershell
docker exec <postgres-task-container> reindexdb -U rokorag --dbname=rokorag --verbose
docker exec <postgres-task-container> psql -U rokorag -d postgres `
  -c "ALTER DATABASE rokorag REFRESH COLLATION VERSION;"
```

Repeat for every database whose `datcollversion` differs from
`pg_database_collation_actual_version(oid)`. Production execution requires a
maintenance plan appropriate to database size and write availability; a normal
`REINDEX DATABASE` takes locks that block writes to the index's table.

## Local debugging endpoints

Development Swarm images connect both Python services to local PyCharm
Python Debug Servers using these default ports:

| Service | PyCharm server port | HTTP endpoint | Override variable |
|---|---:|---|---|
| Orchestration (`rokorag`) | `5678` | `http://localhost:18000` | `APP_DEBUG_PORT` |
| Administration console | `5679` | `CONSOLE_PUBLIC_URL` | `CONSOLE_DEBUG_PORT` |

Both services try their configured PyCharm Debug Server once and continue without
debugging when it is unavailable, allowing the stack to recover unattended after a
Docker restart. Set `APP_DEBUG_WAIT_FOR_SERVER=true` or
`CONSOLE_DEBUG_WAIT_FOR_SERVER=true` when a service must wait for its debugger.
Create two server configurations listening on `5678` and `5679`;
stdout/stderr is redirected to a separate console in each debug session. The
containers connect through
`host.docker.internal`; debugger ports are not published by Docker. Set either
override setting in the Swarm settings JSON if its default port is already in use.
The console service is included in the Swarm deployment.

Debugger mode runs each Uvicorn service as a single process without `--reload`,
so application breakpoints remain in the process connected to PyCharm. Rebuild
or restart a service to load source changes made during a debug session.

Application containers receive no host source-directory bind mounts. All local
and network filesystem enumeration and content reads go through the authenticated
Native Agent using an explicitly configured source ID and source-relative path.
Legacy `local_bind` sources are inactive and cannot supply an indexing scope.

### Durable bulk index jobs

Use these endpoints to operate a job:

- `GET /indexing/jobs/latest` returns the most recently created job, or `null` when no job exists.
- `GET /indexing/jobs/{job_id}` returns discovery, completion, disposition, and failure counts.
- `POST /indexing/jobs/{job_id}/cancel` requests a graceful stop during discovery or completion polling.
- `POST /indexing/jobs/{job_id}/resume` retries remaining cancelled or failed items in a new Workflow run.

The Watched Folders page restores the latest durable job when it loads, polls
job status while work is active, and offers cancel or resume when applicable.
Run the indexing migrations before deploying this version so the bulk-job
tables are available.

## Native indexing submission boundary

The Watched Folders page lists instrumented RokoRAG process instances that submit
work inside the application network. This remains operational telemetry rather
than an authentication boundary. The Native Agent submission broker will provide
the authoritative caller identity for external requests.
Task placement:

Internal Python layout:

- Split the app by package and class responsibilities rather than by separate services.
- Keep the package boundaries narrow so individual responsibilities can be extracted later if needed.

Schema management:

Model catalog:

- The initial model/entity mapping is documented in `../../docs/develop/model-entity-catalog.md`.

Docling runtime note:

- OCR can be switched on or off in Pipeline Config → Document parsing. A saved console choice overrides `do_ocr` in the deployment configuration and `DOCLING_DO_OCR` for new parsing requests. Without a saved choice, deployment configuration applies (default on). Reprocess existing documents to apply a change; document metadata records whether OCR was requested for the indexed parse, not whether it ran on a page.
- The Docling request timeout can be set to 30–3600 seconds on the same tab. New requests read the saved value without redeployment; requests already in progress retain their original timeout. Without a saved value, `timeout_seconds` in `docling.toml` or `DOCLING_TIMEOUT_SECONDS` applies (default 300 seconds).
- Docling is used only as a stateless transformation step on the path to indexing.
- It should not retain long-lived artifacts inside the deployment stack.
- Ideal long-term approach: keep Docling model/dependency assets in a local artifact repository.
- This deployment project does not include building or operating that repository.

Environment configuration:

- Use the saved Swarm settings JSON for non-secret runtime values.
- Passwords are held in Swarm secrets; preserve the deployment state and Docker data.
- The available settings are documented in [Swarm settings](../../docs/reference/settings.md).
- `rokorag.local.toml` is for the locally run Python app and its service URLs.
- PostgreSQL binds to host port `15432` by default to avoid colliding with any local host Docker or database install already using `5432`
- Traefik binds to host ports `18080` and `18443` by default, with the dashboard on `18081`
- PostgreSQL uses digest-pinned Percona PostgreSQL 18.6 with pgvector and TDE available. Encryption is not enabled. This image change supports fresh initialization only: explicitly reset existing development database data before switching; no automatic reset or existing-data migration is provided.
- PostgreSQL 18 uses `/var/lib/postgresql` as the mounted data path in this stack
- Deployment runs pending database migrations as Swarm jobs before application services start.
- Production deployments should build and run the versioned `rokorag-db-migrate` image once per release. The image contains dbmate, the migration manifest, and the SQL migration folders.

The application project remains separate and provides the Python/FastAPI service and workers.

## RabbitMQ indexing pipeline

The installer deploys `rabbitmq`, `scan-worker`, and `indexing-worker` alongside
Docling, FastEmbed, BiFrost, and PostgreSQL. RabbitMQ is the durable filename
backlog. Each runner consumes one file, parses bounded chunks, embeds and saves
those chunks, commits its result receipt, then acknowledges the delivery.

`PIPELINE_QUEUE_COUNT` defaults to four fixed path-hashed queues and four Swarm
runner replicas. Each queue has one active consumer and prefetch one. Do not
change the queue count with work outstanding. Docling and FastEmbed each admit one
request at a time per replica; overload responses make runners wait inline.

`SCAN_SUBMISSION_CONCURRENCY` defaults to 64; discovery buffering is capped by
`SCAN_BUFFER_RECORDS` (1,000) and `SCAN_BUFFER_BYTES` (4 MiB). Observations flush
independently every 100 records or 250 ms. Reconciliation waits for successful
traversal, confirmed publications, and committed observations, independently of
file processing. Queue counts and bytes are available in Console's Queue status.

`PIPELINE_BUFFER_BYTES` bounds a chunk plus its vector; `DOCLING_ARTIFACT_BYTES`
caps the temporary parser response. These do not bound Docling's internal RAM.
The synchronous Docling JSON response is spooled to temporary disk and parsed
incrementally; parser output is never a second durable backlog.

Manual directory indexing is enabled. Native event ingestion is disabled pending
its separate ordering/version validation. Deployment removes obsolete services
and stops changed consumers before migrations. Previous unfinished engine jobs
are not imported; start a new manual scan after installing this development branch.

See [the architecture plan](../../docs/records/decisions/rabbitmq-pipeline-plan.md) and
[validation results](../../docs/records/validation/rabbitmq-validation.md).
