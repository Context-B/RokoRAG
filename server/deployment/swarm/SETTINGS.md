# Administrator settings guide

## PostgreSQL backups

Databasus and PostgreSQL physical-backup prerequisites are required in every
deployment. The first upgrade to these prerequisites restarts PostgreSQL.
The obsolete `BACKUPS_ENABLED` setting is ignored, including `"false"`.
`BACKUPS_WAL_LIMIT_MB` defaults to `"10240"` and caps replication-slot WAL retention.
Open **Dashboard → Backups** to configure S3 or a dedicated administrator-managed
network mount. The host service provisions a restricted backup role and performs
measured storage and database recovery checks. See
[Backup setup and recovery](../../docs/BACKUPS.md) for prerequisites and outstanding
host-loss recovery work. Direct Databasus SFTP is not supported.
`BACKUPS_HTTPS_PORT` defaults to `"8445"`. The gateway uses the existing server
hostname/certificate and checks the Console administrator session on every request.
Allow this port from administrator workstations; port 4005 remains private.
The server does not need a GUI or a manually started tunnel.
Deployment alone does not configure or verify backups. Setup/update/status use
host-measured readiness. The legacy `record-setup` and `record-drill` JSON records
cannot establish protection. Independent recovery verification remains a required
completion gate.

## Managed public addresses

For HTTPS installations, **Console > HTTPS and certificates** and host setup manage
the hostname and certificates. Service URLs are generated together from the saved
`ingress` configuration; do not edit individual `*_PUBLIC_URL` values. The page
shows both current addresses and proposed addresses before applying changes.

Existing duplicated service URLs are accepted on upgrade, but the managed ingress
configuration takes precedence. Saving settings removes those duplicates. Container
environment variables still deliver the generated URLs to Traefik, Console, Keycloak,
SigNoz and other consumers. They are deployment outputs, not independent settings.

The explicitly configured public identity origin may differ from the server origin.
Cloudflare connector origins are managed separately in Chat clients and never fall
back to the internal server address. Internal container endpoints remain separate.

Development configurations without managed ingress can retain explicit service
URLs, including separate hosts and ports. The same shared validation and base-path
normalization apply. Hostname changes and recovery use the existing HTTPS apply
flow to update service configuration and identity callbacks.

## MCP search service

| Setting | Meaning |
|---|---|
| `MCP_ENABLED` | `true` deploys the internal MCP service and enables the backend authorized search API. With Native enabled it also installs the managed tunnel service and its scoped Native proxy. Configure tunnel IDs and keys at runtime in Chat clients. Default: `false`, including existing settings files without this key. Disabling removes MCP on the next update and disables backend authorized search. |
| `MCP_OPENAI_ENABLED` | Default `true`. Deploy the existing OpenAI MCP instance when MCP is enabled; independently stop its managed tunnels when false. |
| `MCP_CLAUDE_ENABLED` | Legacy deployment setting. Claude's saved Chat clients row now controls enablement. With global MCP enabled, the Claude supervisor waits for a finalized connection. |
| `ROKORAG_CLAUDE_ORIGIN` | Legacy deployment default. Saved Claude origins take precedence and pending/deleted connections remain disabled. Set the origin through Finalize Tunnel Connection in Chat clients. |
| `ROKORAG_CLAUDE_LOCAL_PORT` | Default `7448`. Native's separate loopback Claude OAuth listener; must differ from the OpenAI listener when both are enabled. |
| `MCP_AUTH_MODE` | `native_single_user` enables the Native chat transport and document authorization. This remains the transport setting for both single-user and Entra identity. |
| `MCP_IDENTITY_MODE` | Deployment-owned chat identity: `native_single_user` or `entra`. Interactive setup/update/repair asks for this mode and defaults to the saved value; a legacy settings file without a value requires a choice. Switching to single-user access requires a separate security confirmation because all chat users then share one Windows identity for document trimming. For unattended runs, use the saved value or supply `--chat-identity`; a switch to single-user still requires an interactive security confirmation. After selecting `entra`, configure it under Chat clients → Configure chat identity before using SSO; the form is read-only in single-user mode. Legacy `okta` is Claude-only and requires `MCP_OPENAI_ENABLED=false`. Never pair enterprise identity with `MCP_DOCUMENT_AUTHZ_STUB=true`. |
| `ROKORAG_CHAT_LOCAL_PORT` | Native loopback OAuth port, default `7447`, applied through the paired controller. |

MCP listens at `http://mcp:8025/mcp` inside the stack's overlay network. It has
no published host port or Traefik route. It calls `http://rokorag:8000` and receives
no database, Native controller, or OpenAI credentials. The health check performs
service readiness, not an authorized retrieval query. Documents must already be indexed
with a compatible embedding model for searches to succeed.

Claude uses `http://mcp-claude:8025/mcp` on the same private network. Configure an
installation-owned named Cloudflare Tunnel to route the configured hostname to
`http://mcp-claude:8025`. Enter its tunnel UUID and tunnel token in **Chat clients →
+ Add chat client → Claude → Add New Tunnel Connection**. Native stores the token; the manager passes it only to
the `cloudflared` child environment. Do not put the token in deployment JSON.
ChatGPT uses its own Cloudflare tunnel and hostname. Configure it in Chat clients.

To obtain the token, use Cloudflare's **copy command** button in the connector setup
instructions. The displayed command may truncate the token. For Windows, extract
the final argument from `cloudflared.exe service install <TOKEN>`. For Docker,
extract the value after `--token` in
`docker run cloudflare/cloudflared:latest tunnel --no-autoupdate run --token <TOKEN>`.
Paste only the token value into RokoRAG's **Cloudflare token** field during **Add New Tunnel Connection**.
You do not need to execute the copied command; RokoRAG runs the connector.

Save **Add New Tunnel Connection** before configuring DNS: cloudflared starts with only its UUID
and token, allowing Cloudflare to detect the connector and enable **Continue**.
Then create the hostname
route in Cloudflare and enter its HTTPS origin in **Finalize Tunnel Connection**. Native
acknowledgement activates the MCP listener automatically. Database migration 012
adds pending origins and acknowledgement status while preserving existing rows.
One deployment installs this capability; later finalization needs no deployment edits.

Deploy the updated Native version before RokoRAG. Deployment now configures and checks
both Native OAuth contexts, including an explicitly disabled Claude context when
Claude is off. See [Connect Claude to RokoRAG](../../docs/NATIVE_CHAT_SETUP.md#connect-claude-to-rokorag).

Use the existing deployment settings/state pair. For an installation configured
with an ignored local settings file, `scripts/deploy.py update --config <path>` uses that same deployment. Copying settings to a new
path does not transfer the original deployment state.

Configure ChatGPT registration and its Cloudflare route in **Chat clients**.

Edit **development.json** in this directory. It is the only deployment settings file you normally edit. It contains actual non-secret values, with no environment-variable references.

Run `uv run python scripts/deploy.py plan` to validate and preview changes without touching running services. Run `uv run python scripts/deploy.py update` to apply them. For a setting-specific explanation, run `uv run python scripts/deploy.py explain KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME`.

The adjacent JSON schema provides the same descriptions to editors that support JSON schema help. The deploy app reads these descriptions for validation errors and the explain command.

## Installation options

| Setting | Purpose and recovery guidance |
|---|---|
| `version` | Settings file format version. Keep 1; this is not the application version. |
| `stack` | Swarm installation name. Keep rokorag for this installation. If resources appear missing, check the selected stack. Use a separate settings file for a new installation; do not rename the current one by editing this value. |
| `docker_context` | Docker context selecting the engine to deploy to. Check docker context ls if the engine cannot be reached. Changing this value does not move the installation to another engine. |
| `observability` | Whether to deploy the SigNoz services. If disabled, monitoring links may be unavailable. Disabling this option does not delete existing services or telemetry data. |
| `native_agent` | Enables Native access through the protocol 3 shared application gateway. Native must be installed, reachable and paired. This does not enable per-service identities or require SPIRE. Disabling it does not install an alternative native implementation or remove existing services. |
| `insecure_local_development` | Explicit selection of the current HTTP development profile. Keep true only for this development installation. Setting false does not configure certificates or production security. |

## Service settings

Values are literal strings. This table follows `development.schema.json`; use
`deploy.py explain NAME` for the validator description.

| Setting | Purpose |
| --- | --- |
| `APP_DEBUG_PORT` | TCP listener port for App Debug. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `APP_DEBUG_WAIT_FOR_SERVER` | Whether startup waits for a PyCharm debug server. Keep false for normal updates. If the service waits during startup, start the configured debug server or set this to false. |
| `APP_ENV` | Runtime mode. Keep development for this Swarm profile; changing this value does not turn the stack into a production deployment. |
| `APP_HOST_PORT` | TCP listener port for App. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `APP_VERSION` | Legacy image-tag fallback. The deploy app versions built images automatically; normally omit this setting and do not edit image hashes in deployment state. |
| `CONSOLE_DEBUG_PORT` | TCP listener port for Console Debug. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `CONSOLE_DEBUG_WAIT_FOR_SERVER` | Whether startup waits for a PyCharm debug server. Keep false for normal updates. If the service waits during startup, start the configured debug server or set this to false. |
| `CONSOLE_HOST_PORT` | TCP listener port for Console. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `CONSOLE_PUBLIC_URL` | Generated from saved HTTPS settings for managed installations; change it through HTTPS and certificates. Existing duplicate values are ignored and removed when settings are saved. Explicit URLs remain supported for development without managed ingress. Browser-facing Console address, including scheme and port. If a link or login redirect fails, verify the published port, hostname, and any identity-provider redirect URI together. localhost refers to the computer running the browser. |
| `CRAWL_PATH_CASE_SENSITIVE` | Optional source path case-sensitivity override. Leave empty for the existing default. If paths match incorrectly, verify the source filesystem semantics before overriding it. |
| `DOCLING_ARTIFACT_BYTES` | Maximum temporary parser response bytes per active file; not Docling internal RAM. |
| `DOCLING_AUDIO_ENABLED` | Enable optional audio transcription service and persistent Whisper tiny model download. |
| `DOCLING_CPU_IMAGE` | Reviewed CPU Docling upstream override; requires a matching custom release. |
| `DOCLING_GPU_UUID` | Intended GPU for DOCLING. Use deploy.py gpu to select by model and memory; empty selects CPU. Docling selection enables CUDA and requires the NVIDIA default Docker runtime; FastEmbed selects the CPU or GPU image automatically from its saved GPU choice. |
| `DOCLING_HOST_PORT` | TCP listener port for Docling. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `DOCLING_IMAGE` | Optional upstream image override for Docling. Usually omit it to use the tested pinned image. If pulling fails, check registry access and the exact image reference; do not substitute an arbitrary latest version. |
| `DOCLING_TIMEOUT_SECONDS` | Runner HTTP timeout for synchronous Docling conversion; timed-out tasks retry inline. |
| `EMBEDDING_CONCURRENCY` | Total stage processors across replicas (at most 4 workers per replica), 1–64 (default 1), limited by PIPELINE_QUEUE_COUNT. Configure during interactive deployment; --yes keeps saved choices. |
| `FASTEMBED_GPU_UUID` | Intended GPU for FASTEMBED. Use deploy.py gpu to select by model and memory; empty selects CPU. Docling selection enables CUDA and requires the NVIDIA default Docker runtime; FastEmbed selects the CPU or GPU image automatically from its saved GPU choice. |
| `FASTEMBED_HOST_PORT` | TCP listener port for Fastembed. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `FASTEMBED_VOLUME_EXTERNAL` | Legacy import compatibility setting. Swarm deployment always preserves the model volume as an external resource; changing this flag has no effect. |
| `FASTEMBED_VOLUME_NAME` | Docker volume holding fastembed data. Keep the installed name. A new name selects different storage; it does not move or restore data. If data appears missing, inspect the original volume before changing anything. |
| `INDEXING_EXCLUDE_PATTERNS` | JSON array of global indexing exclusion globs, combined with folder exclusions. Use [] to disable global exclusions. Delivered as a versioned Docker config; no image rebuild needed for pattern changes. |
| `KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME` | Initial Keycloak administrator username, not a password. It is only the installation-time account: after a verified human administrator signs in, deployment retires it and later setup uses the host maintenance credential instead. On an existing database, changing it does not rename or recover an administrator. If login fails, check the selected realm and the existing Keycloak account before changing credentials. |
| `KEYCLOAK_HOST_PORT` | TCP listener port for Keycloak. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `KEYCLOAK_IMAGE` | Optional upstream image override for Keycloak. Usually omit it to use the tested pinned image. If pulling fails, check registry access and the exact image reference; do not substitute an arbitrary latest version. |
| `KEYCLOAK_MEMORY_LIMIT` | Keycloak container memory limit, such as 1g. If Keycloak is killed for lack of memory, check Docker Desktop memory availability before increasing this limit. |
| `KEYCLOAK_PUBLIC_URL` | Generated from saved HTTPS settings for managed installations; change it through HTTPS and certificates. Existing duplicate values are ignored and removed when settings are saved. Explicit URLs remain supported for development without managed ingress. Browser-facing Keycloak address, including scheme and port. If a link or login redirect fails, verify the published port, hostname, and any identity-provider redirect URI together. localhost refers to the computer running the browser. |
| `LITELLM_HOST_PORT` | TCP listener port for Litellm. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `LITELLM_PUBLIC_URL` | Generated from saved HTTPS settings for managed installations; change it through HTTPS and certificates. Existing duplicate values are ignored and removed when settings are saved. Explicit URLs remain supported for development without managed ingress. Browser-facing Litellm address, including scheme and port. If a link or login redirect fails, verify the published port, hostname, and any identity-provider redirect URI together. localhost refers to the computer running the browser. |
| `MCP_AUTH_MODE` | Authorization is required. Native single-user is implemented; local_ad and entra are To Be Implemented and rejected by deployment. |
| `MCP_CLAUDE_ENABLED` | Legacy setting. Claude enablement is now managed by its saved Chat clients connection; MCP_ENABLED remains the global gate. |
| `MCP_DOCUMENT_AUTHZ_STUB` | Must remain false. Every deployment requires Native authentication and file-permission checks; the former allow-all development bypass has been removed. |
| `MCP_ENABLED` | Deploy authorized internal MCP search. Requires Native pairing; deployment configures Native authorization and its issuer. No MCP host port is published. |
| `MCP_IDENTITY_MODE` | Deployment-owned chat identity policy for both ChatGPT and Claude. Interactive deployment asks and defaults to the saved value; switching to single Windows user requires security confirmation. Entra obtains the user's on-premises AD SID through Graph; legacy Claude-only Okta reads the AD SID from a configured user-profile attribute. Configure the provider in Chat Clients before enterprise use. |
| `MCP_OPENAI_ENABLED` | Enable the existing OpenAI MCP tunnel instance. |
| `NATIVE_AGENT_CLIENT_MODE` | Managed from the top-level native_agent option. When enabled the workload uses its private native proxy. If RPCs fail, check the Native Agent, role certificate maintenance and proxy health; do not bypass the proxy. |
| `OAUTH2_PROXY_COOKIE_SECURE` | Whether the browser sends the session cookie only over HTTPS. Keep false for this explicit HTTP development profile. If sign-in loops, check that the cookie setting matches the public URL scheme. |
| `OAUTH2_PROXY_IMAGE` | Optional upstream image override for Oauth2 Proxy. Usually omit it to use the tested pinned image. If pulling fails, check registry access and the exact image reference; do not substitute an arbitrary latest version. |
| `OAUTH2_PROXY_PUBLIC_URL` | Generated from saved HTTPS settings for managed installations; change it through HTTPS and certificates. Existing duplicate values are ignored and removed when settings are saved. Explicit URLs remain supported for development without managed ingress. Browser-facing Oauth2 Proxy address, including scheme and port. If a link or login redirect fails, verify the published port, hostname, and any identity-provider redirect URI together. localhost refers to the computer running the browser. |
| `OAUTH2_PROXY_WHITELIST_DOMAINS` | Comma-separated host:port destinations allowed after login. If a return URL is rejected, add only the exact intended destination and check its matching PUBLIC_URL. Do not use a wildcard to hide a configuration error. |
| `PARSING_CONCURRENCY` | Total stage processors across replicas (at most 4 workers per replica), 1–64 (default 1), limited by PIPELINE_QUEUE_COUNT. Configure during interactive deployment; --yes keeps saved choices. |
| `PIPELINE_BUFFER_BYTES` | Maximum bounded chunk plus estimated vector bytes per runner. |
| `PIPELINE_QUEUE_COUNT` | Path-hashed queues and Swarm runner replicas, 4–64 (default 4). Empty and stop the backlog before changing. |
| `POSTGRES_DB` | Application database name. Keep the installed name. If tables appear missing, verify the selected database and volume; changing this value does not migrate existing data. |
| `POSTGRES_HOST_PORT` | TCP listener port for Postgres. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `POSTGRES_USER` | PostgreSQL login used by the services. Keep the installed role. If authentication fails, verify the existing database role and its Swarm secret; editing this value does not create or rename a role. |
| `POSTGRES_VOLUME_EXTERNAL` | Legacy import compatibility setting. Swarm deployment always preserves this volume as an external resource; edit POSTGRES_VOLUME_NAME only as part of an explicit data migration. |
| `POSTGRES_VOLUME_NAME` | Docker volume holding postgres data. Keep the installed name. A new name selects different storage; it does not move or restore data. If data appears missing, inspect the original volume before changing anything. |
| `PYDEVD_PYCHARM_VERSION` | Debugger package version installed in development images. If attachment fails after an IDE upgrade, match the version required by PyCharm and run update to rebuild affected images. |
| `RABBITMQ_USER` | Development RabbitMQ user. Password uses the existing protected database secret. |
| `ROKORAG_CHAT_LOCAL_PORT` | Native loopback OAuth listener, configured through pairing by RokoRAG deployment. |
| `ROKORAG_CLAUDE_LOCAL_PORT` | Separate Native loopback listener for Claude OAuth. |
| `ROKORAG_CLAUDE_ORIGIN` | Legacy origin default. Use Finalize Tunnel in Chat clients to set the authoritative public HTTPS origin. |
| `ROKORAG_SEARCH_TRACE` | Temporary development search diagnostics: log queries, candidate passages, Native authorization details and MCP results. Set false and redeploy to disable. Credentials are excluded. |
| `ROKORAG_WINDOWS_AUTH_BIND` | Windows Native listener bind IP. |
| `ROKORAG_WINDOWS_AUTH_CERTIFICATE` | Absolute Windows path to the Native authentication PEM certificate. |
| `ROKORAG_WINDOWS_AUTH_KEY` | Absolute Windows path to its PEM private key; restrict access to the Native service account. |
| `ROKORAG_WINDOWS_AUTH_PORT` | Separate Native Windows authentication TCP port. |
| `ROKORAG_WINDOWS_AUTH_PROVIDER` | MCP connection allowed to use Windows sessions. |
| `ROKORAG_WINDOWS_AUTH_URL` | Optional Native HTTPS /auth/windows/token URL for Windows MCPB authentication. Empty disables the listener. |
| `SCAN_BUFFER_BYTES` | Direct scan consumer capacity; independent of file processing activity capacity. |
| `SCAN_BUFFER_RECORDS` | Direct scan consumer capacity; independent of file processing activity capacity. |
| `SCAN_SUBMISSION_CONCURRENCY` | Direct scan consumer capacity; independent of file processing activity capacity. |
| `SIGNOZ_CLICKHOUSE_VOLUME_NAME` | Docker volume holding signoz clickhouse data. Keep the installed name. A new name selects different storage; it does not move or restore data. If data appears missing, inspect the original volume before changing anything. |
| `SIGNOZ_FLUENT_HOST_PORT` | TCP listener port for Signoz Fluent. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `SIGNOZ_HOST_PORT` | TCP listener port for Signoz. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `SIGNOZ_KEEPER_VOLUME_NAME` | Docker volume holding signoz keeper data. Keep the installed name. A new name selects different storage; it does not move or restore data. If data appears missing, inspect the original volume before changing anything. |
| `SIGNOZ_OTLP_GRPC_HOST_PORT` | TCP listener port for Signoz Otlp Grpc. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `SIGNOZ_OTLP_HTTP_HOST_PORT` | TCP listener port for Signoz Otlp Http. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `SIGNOZ_PUBLIC_URL` | Generated from saved HTTPS settings for managed installations; change it through HTTPS and certificates. Existing duplicate values are ignored and removed when settings are saved. Explicit URLs remain supported for development without managed ingress. Browser-facing Signoz address, including scheme and port. If a link or login redirect fails, verify the published port, hostname, and any identity-provider redirect URI together. localhost refers to the computer running the browser. |
| `SIGNOZ_USER_ROOT_EMAIL` | SigNoz bootstrap administrator email. Changing this setting is not an account-recovery procedure for an already initialized SigNoz database. Use existing account management if login fails. |
| `SIGNOZ_USER_ROOT_ORG_NAME` | Organization name used for SigNoz bootstrap. Keep the existing value after initialization; changing it does not rename an existing organization. |
| `STACK_NAME` | Managed from the top-level stack setting. Do not add a second value here. Changing a stack name selects different Swarm resources and is not a rename operation. |
| `TRAEFIK_DASHBOARD_ENABLED` | Whether the Traefik dashboard route is enabled. A 404 is expected when false. Enable only when you need the dashboard, then run update. |
| `TRAEFIK_DASHBOARD_PORT` | TCP listener port for Traefik Dashboard. Use a number from 1 to 65535. If the port is busy, identify its owner or choose a free port and update the corresponding public URL/client setting. Swarm publishes development ports on the selected node; these are not loopback-only bindings. |
| `TRAEFIK_DASHBOARD_PUBLIC_URL` | Generated from saved HTTPS settings for managed installations; change it through HTTPS and certificates. Existing duplicate values are ignored and removed when settings are saved. Explicit URLs remain supported for development without managed ingress. Browser-facing Traefik Dashboard address, including scheme and port. If a link or login redirect fails, verify the published port, hostname, and any identity-provider redirect URI together. localhost refers to the computer running the browser. |

Deployment enforces `PIPELINE_QUEUE_COUNT` 4–64. The lower-level runtime tolerates
1–64, but 1–3 is not a supported deployment setting.

## When something goes wrong

- **Invalid or missing value:** the error identifies the JSON field. Use `scripts/deploy.py explain <setting>` and correct that field; run `plan` again before applying it.
- **Login failure:** a bootstrap username is not an account reset. Check the existing identity mode, realm, account, and redirect URLs. Every installation now requires Keycloak sign-in. See [identity setup](../../docs/IDENTITY_SETUP.md) when upgrading from no-auth.
- **Missing or mismatched secret:** do not paste a password into the JSON or edit the recorded fingerprint. Use the documented explicit repair/import procedure with the original credentials. Credential rotation is a separate operation.
- **Identity maintenance unavailable:** run `scripts/deploy.py identity-recovery --config PATH --status` on the Docker host. Human sign-in keeps working; automated identity setup, policy updates and recovery need the host maintenance credential. See [identity setup](../../docs/IDENTITY_SETUP.md).
- **Missing data or volume:** do not change the volume name to make the error disappear. Locate or restore the existing volume first.
- **Service failure:** run `scripts/deploy.py status`, then inspect that service with `docker service ps <name>` and its logs. Correct the responsible setting or prerequisite and retry update.

The ignored `.local/swarm/rokorag-development.state.json` is automatic bookkeeping: image hashes, migration results, volume metadata, and Swarm secret references. Do not edit it to repair an installation. The stack template and schema are maintained with the application code; administrators edit development.json.

## Filename queue and runner limits

| Setting | Meaning |
|---|---|
| `RABBITMQ_USER` | Development broker login; its password uses the existing protected database secret. |
| `PIPELINE_QUEUE_COUNT` | Fixed number of path-hashed queues and Swarm runners; default 4, range 4–64. Empty and stop the development backlog before changing it. |
| `PIPELINE_BUFFER_BYTES` | Maximum chunk plus vector estimate per runner; default 4 MiB. |
| `DOCLING_ARTIFACT_BYTES` | Maximum temporary JSON response per active file; default 1 GiB. Does not bound Docling internal RAM. |
| `SCAN_SUBMISSION_CONCURRENCY` | Outstanding confirmed publications; default 64. |
| `SCAN_BUFFER_RECORDS` | Buffered discoveries; default 1,000. |
| `SCAN_BUFFER_BYTES` | Buffered discovery bytes; default 4 MiB. |
# Global indexing exclusions

Set `settings.INDEXING_EXCLUDE_PATTERNS` in `development.json` to a JSON array
encoded as a string, for example `"[\"~$*\", \"*.tmp\"]"`. The default installation
uses `"[\"~$*\"]"` to exclude Office owner/lock files. Use `"[]"` for no global
exclusions. Empty patterns and non-string entries are rejected.

Run `uv run python scripts/deploy.py update` to apply edits. The installer creates a
content-versioned Docker config at `/run/configs/indexing.json` for the API,
scan workers, and indexing workers. Changing this setting updates the config
and affected services without rebuilding images. Each scan combines global
patterns with its folder exclusions and sends them to the Native Agent too.
Already queued tasks are not removed by a configuration change.

Local runs use `deployment/indexing.json`; `ROKORAG_INDEXING_CONFIG` can select a
different file. Settings are read once per process. The internal `.vfi-root`
marker is always excluded independently of configurable patterns.
# Docling OCR and table settings

Edit `deployment/docling.toml`. All example settings are commented out to preserve
the current defaults. Uncomment only the options to override, then run
`uv run python scripts/deploy.py update`. Invalid settings are rejected before deployment.
The file is mounted at `/run/configs/docling.toml` as a versioned Docker config
shared by the API and workers; setting changes do not require an image rebuild.

The file exposes OCR engine/language, OCR enable/force flags, the empty-PDF OCR
fallback, and fast/accurate table recognition. Engine names map to Docling Serve
OCR presets. Language codes and model availability depend on the selected engine
(for example, Tesseract commonly uses `eng` for English). Configuration does not
install engines or download model weights. Layout and VLM model selection are
not exposed by this file.

Explicit file values override `rokorag.local.toml` and `DOCLING_*` environment values.
Local runs read the same file; `ROKORAG_DOCLING_CONFIG` can select a different path.

## Native connection recovery after downtime

Current deployments use protocol 3 with one application identity and gateway.
Host maintenance renews the application certificate with its existing key and
updates the gateway. Ordinary connection failures do not trigger re-pairing.
Missing identity material requires explicit administrator recovery.

See [Native pairing](../../docs/NATIVE_PAIRING.md) for renewal, interrupted updates,
address changes and replacement. SPIRE enrollment and trust-bundle recovery are
not part of this deployment.

## GPU selection

Interactive `setup`, `update`, `repair`, and `gpu` first check the selected Docker
engine's NVIDIA runtime and discover available GPUs. Only when usable GPUs are
found do they ask `Configure local GPUs? [y/N]`. Answer No (or press Enter) to
clear both saved GPU selections and use CPU execution. Answer Yes to choose a
device for each service from the discovered inventory. At the device prompts,
press Enter to keep each saved selection.
If the NVIDIA runtime is absent, is not Docker's default, or no GPUs are
available, GPU configuration reports that integration is unavailable and leaves
saved choices unchanged. Deployment then uses CPU for Docling and FastEmbed on
that run. `--yes` skips configuration prompts and keeps saved choices; the same
CPU fallback applies if integration is unavailable. A stale selected UUID on a
working GPU host still needs explicit reselection. Saved CPU choices bypass GPU
checks. Other discovery failures, such as an image pull error, remain errors.

Run `uv run python scripts/deploy.py gpu` (or add `--config path/to/settings.json`).
The installer queries the selected Docker engine using a temporary Ubuntu container,
which may download `ubuntu:24.04`, and displays NVIDIA GPU model names and memory.
Choose a numbered GPU or CPU separately for Docling and FastEmbed. Selecting the
same GPU for both records a shared-device choice. Existing choices are the defaults;
a missing saved GPU requires an explicit replacement or CPU selection.

The command saves `DOCLING_GPU_UUID` and `FASTEMBED_GPU_UUID` in `settings` without
restarting services. No manual UUID lookup or JSON editing is required. Selecting a GPU enables Docling CUDA inference on deployment; an empty selection
forces CPU inference. FastEmbed selects the CPU or GPU image automatically from its saved GPU choice. Discovery failure leaves
settings untouched. The command is interactive and does not accept `--yes`.

### Docling CUDA prerequisites

Swarm GPU execution requires the NVIDIA runtime installed and registered on the
selected Docker engine, and configured as Docker's default runtime. If the runtime
is missing, install and register [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
on that engine host before retrying. If it is already registered, configure the
default runtime rather than reinstalling it. On
Docker Desktop, merge `"default-runtime": "nvidia"` into Settings > Docker Engine
and apply/restart. On Linux, use NVIDIA Container Toolkit's
`nvidia-ctk runtime configure --runtime=docker --set-as-default` and restart Docker.
The installer reports this prerequisite rather than restarting the entire engine.

The selected UUID is supplied to both the NVIDIA runtime and CUDA, so the chosen
physical GPU becomes Docling's `cuda:0`. No exclusive GPU reservation is created.
The Docling image must contain CUDA-enabled PyTorch compatible with the host
NVIDIA driver. Deployment tests CUDA computation in the built image before
replacing services; startup repeats that check. Update the host driver or choose
a compatible Docling base image using `DOCLING_IMAGE` if this check fails.
GPU activation covers Docling's configured accelerator; OCR engine GPU support
must be verified separately. CPU selection does not require an NVIDIA runtime.

The CUDA check prints the installed NVIDIA driver version, its CUDA driver API
version, and the image's PyTorch CUDA version. An older CUDA major version stops
deployment with an explicit driver-upgrade message. Minor-version differences
are allowed, following NVIDIA's CUDA minor compatibility rules; the GPU
computation check must still pass. These checks run on the selected Docker host,
including when deploying from another machine.

### FastEmbed CPU and GPU images

The FastEmbed device prompt in `uv run python scripts/deploy.py update` selects the image
variant automatically. CPU installs the locked `fastembed-service` dependency
extra; a GPU installs `fastembed-gpu-service`, including ONNX Runtime GPU and
CUDA 12/cuDNN libraries. Both variants use `deployment/Dockerfile.fastembed`.
Changing the selection changes the build inputs, so no `--rebuild` flag is needed.
The CPU and GPU Python packages are mutually exclusive.

The chosen UUID is exposed through the NVIDIA runtime and CUDA. FastEmbed uses
CUDA explicitly for model downloads/readiness checks and inference. Deployment
checks the driver and executes an ONNX operation on CUDA before replacing the
service; startup repeats the check. A failed CUDA provider is an error rather
than silently serving embeddings on CPU. Selecting CPU again restores the CPU
image. Docling and FastEmbed may use the same GPU or separate GPUs.

### RapidOCR on PyTorch

The Docling image configures its `rapidocr` preset with `backend="torch"` and
preloads the English, Chinese, and Latin Torch model sets. `deployment/docling.toml`
selects `ocr_engine = "rapidocr"`; the configured OCR language is still passed to
Docling. Detection, classification, and recognition follow Docling's selected
CPU/CUDA device. Full-page OCR and empty-PDF fallback settings are unchanged.

Run `uv run python scripts/deploy.py update` to rebuild the image and distribute the
updated OCR config. Setting `ocr_engine = "auto"` restores Docling's automatic
engine selection, which can choose CPU ONNX Runtime in this image.

### Concurrent processors

Interactive `scripts/deploy.py setup`, `update`, and `repair` ask for the number of file
pipelines first (4–64, default 4), then independently for concurrent parsing
conversions and embedding requests. Each stage defaults to 1 and cannot exceed
the selected pipeline count. Enter keeps the saved value, capped to the selected
pipeline count if it was reduced; `--yes` validates saved values without prompting.
Empty and stop the development backlog before changing the pipeline count because
it changes how file paths map to queues.

`PARSING_CONCURRENCY` and `EMBEDDING_CONCURRENCY` specify total stage capacity.
The installer splits each total across equal-sized replicas, using the largest
worker count from 1–4 that divides the total exactly. For example, 6 becomes
2 replicas × 3 workers, 10 becomes 5 × 2, and 12 becomes 3 × 4.
Docling's admission limit matches its worker count; FastEmbed limits active
requests per replica. All replicas retain the selected GPU and Swarm distributes
requests through the existing service address. Each process loads its own models. These settings allow different files to
process concurrently; they do not change page batching or parallelize the chunks
of an individual file. `PIPELINE_QUEUE_COUNT` sets both the queue count and indexing-worker replicas. The installer automatically rebuilds changed service code on update.

### File processing retries

Parser socket operations time out after 300 seconds (five minutes) by default (`DOCLING_TIMEOUT_SECONDS`,
or `timeout_seconds` in `deployment/docling.toml`). This is a socket timeout, not
a total conversion deadline. Each file delivery allows two retries after its first
transient processing failure, shared across stages. Exhaustion is logged and stored
as a failed file result before acknowledging the task. Parser-busy responses do not
consume this budget. Broker redelivery starts a fresh budget; scan recovery and
waiting for the database to persist a result remain separate.

## Native identity maintenance and runtime configuration recovery

The root-owned host maintenance timer renews the single application certificate
and updates the gateway's Swarm secrets and configuration. Consumers continue
using the same private gateway address. There are no per-service certificates,
SPIRE registrations or trust-bundle forwarding workers.

The `native-configuration-worker` reapplies saved folder and chat configuration
through the shared gateway after restarts and retries after connectivity returns.
It does not issue or renew credentials. Native remains responsible for its local
identity; PostgreSQL remains authoritative for application configuration.

Liveness and readiness are separate: a running worker can still report that Native
configuration is not ready. Setup requires successful synchronization. Scans wait
for source hydration; connection failure does not authorize deletion reconciliation.
See [Native pairing](../../docs/NATIVE_PAIRING.md) for diagnostics and recovery.

## Scan retry limits

`deployment/indexing.json` is shipped as a versioned Docker config to the API and
pipeline workers. It contains these scan settings alongside the global exclusions:

- `scan_max_attempts`: **3** attempts per scan delivery, including the first attempt.
- `scan_response_timeout_seconds`: **30** seconds waiting for each Native scan response.

Both must be positive integers. Redeploy after editing this file. The response timeout runs only while
awaiting Native data, not while the consumer is applying downstream backpressure.
The existing overall Native inventory RPC timeout still applies.

Failures retry from the saved checkpoint, with the existing short backoff. Once
attempts are exhausted, the job records an error and the scan delivery is acknowledged
so the next request can run. Failure is committed before acknowledgement; cancellation
and newer runs are protected from stale failure updates. An unsuccessful discovery
does not permit deletion reconciliation. Previously accepted file tasks remain durable.
The attempt budget restarts on broker redelivery; a database outage retains the
scan delivery until its terminal state can be recorded safely.

Provider API keys, endpoints, and model associations are configured at runtime. See [model sources](../../docs/MODEL_SOURCES.md). LiteLLM uses the RokoRAG adapter image; provider keys are not imported as Swarm secrets.
# MCP document authorization test override

`settings.MCP_DOCUMENT_AUTHZ_STUB` only accepts `"false"` (default). Every deployment
uses Native's `FileAuthorization.AuthorizeChatBatch` RPC. The former environment
override no longer permits an allow-all policy. Tests inject isolated implementations.

## Temporary search diagnostics

Development deployments enable `ROKORAG_SEARCH_TRACE` on `rokorag`, `mcp`, and
`mcp-claude`. Set `settings.ROKORAG_SEARCH_TRACE` to `"false"` in the saved Swarm
configuration and redeploy to disable it. Direct Compose development enables
it on the API; standalone MCP processes can use `ROKORAG_SEARCH_TRACE=true`.

After rebuilding and redeploying, run the same query and result limit in each
chat client. Read `docker service logs --since 10m rokorag_rokorag`,
`docker service logs --since 10m rokorag_mcp`, and
`docker service logs --since 10m rokorag_mcp-claude` (replace `rokorag` with your stack
name). Filter for `SEARCH_TRACE` and follow the shared `request_id`.

Events include queries, model preparation, ranked candidate text and scores,
Native authorization requests/decisions and exact gRPC failures, backend response
bodies, and the structured result returned by the MCP tool. Candidate text is
the exact database projection used by search (up to 32,001 characters per chunk).
Tokens and request headers are not logged. Long event payloads are split into
numbered parts; concatenate their `payload` strings before parsing that JSON.
`mcp.response` records the tool result before the MCP SDK serializes the envelope.
# HTTPS ingress

Server setup requires HTTPS and offers ACME, provided certificates, or generated
certificates with a requested lifetime. Later runs ask whether to change SSL settings
(default No). Use **Console → HTTPS and certificates** or `scripts/deploy.py https`
for subsequent management. The top-level `ingress` object records the non-secret
configuration. Certificates, DNS credentials, and ACME state remain in the
host-owned installation directory. HTTPS uses one hostname and task paths on
port 443; previous UI ports are no longer published. See
[HTTPS setup and recovery](../../docs/HTTPS_SETUP.md).
