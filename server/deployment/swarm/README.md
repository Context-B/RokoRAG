# Swarm development deployment

> Current Native trust model: protocol 3 pairs one Docker application through one
> shared gateway. Use [Getting started](../../../docs/install/install.md) and
> [Native pairing](../../../docs/operate/native-pairing.md) for supported installation and
> recovery. Historical WSL and migration evidence below is not current setup guidance.

For WSL2 Docker prerequisites, first-run Console identity, and ChatGPT setup,
see [install.md](../../../docs/install/install.md).

Edit [development.json](development.json) for non-secret deployment settings.
For each value's purpose and recovery guidance, see [settings.md](../../../docs/reference/settings.md)
or run `uv run python scripts/deploy.py explain SETTING_NAME`. JSON-aware editors can
also show descriptions from the adjacent schema. Run `scripts/deploy.py plan` to
validate an edit before applying it with `scripts/deploy.py update`.

`scripts/deploy.py` now provides the Swarm migration and update entry point. This profile
supports a single Linux Swarm node in Docker Desktop or standalone WSL2, with the
existing Windows Native Agent optionally enabled. It retains the development HTTP URLs,
ports, debugging support, database, model cache, and optional SigNoz services.
It is an explicitly insecure development profile, not a production deployment.
Swarm published ports do not retain Compose's loopback-only bindings: they are
published in host mode on the selected node. Use this profile on a trusted
development machine/network.

## Historical standalone WSL2 Docker Engine notes

This earlier development topology is superseded by Windows Native plus a separate
Linux Docker host. Do not use it as the current installation procedure.

The same single-node Swarm profile also runs on Docker Engine installed inside
WSL2, without Docker Desktop. Install and enable Docker under WSL systemd, create
the Swarm there, and install NVIDIA Container Toolkit if GPU services are enabled.
Verify CUDA from both the FastEmbed and Docling images: in WSL, setting only
`NVIDIA_VISIBLE_DEVICES` may still expose every GPU, so use the configured GPU
UUID with `CUDA_VISIBLE_DEVICES` and check the device used by each workload.

Prefer the direct WSL target: run `deploy.py engine` and choose the distribution.
It saves `wsl_distribution` and invokes the Linux Docker CLI through `wsl.exe`.
No Windows Docker CLI or SSH server is needed for that path. Alternatively,
create a Windows Docker context that connects to the WSL Engine through SSH,
using a dedicated key and an SSH server bound to WSL localhost. Do not expose
the Docker API on an unauthenticated TCP port. Use a separate ignored settings
file, for example `.local/swarm/rokorag-wsl-development.json`, copied from
`development.json` with `docker_context` set to the WSL context. Its deployment
state is separate from the Docker Desktop installation. Pass
`--config .local/swarm/rokorag-wsl-development.json` to each `plan`, `setup`, `update`,
and `status` command; confirm the saved target before deployment.
Fresh WSL volumes do not require copying development data from Desktop.

Current deployments use one Native gateway and one application credential. Native
must be reachable from Docker and paired through the installation workflow.

For development after Windows logon, start the WSL distro so its enabled Docker
and SSH services start under systemd. An unattended production boot requires a
separate Windows startup arrangement. An existing Claude or GPT connection
should be checked after controller recovery; the deployment health check proves
Native RPC access but does not exercise an external chat session.

## Install a Swarm deployment

Use the release bundle platform setup script, or
`uv run python scripts/deploy.py install --config PATH`. The installer initializes
Swarm, generates fresh credentials directly into its secret store, prepares
resources and uses protocol 3 Native pairing. Existing installations reuse saved configuration
and deployment state. Application Compose takeover and plaintext credential
import are no longer supported.

The tracked `deployment/swarm/development.json` contains editable non-secret
settings and installation options. The deploy app never rewrites it during an
update. Automatic image references, secret names/fingerprints, completed
migration records, and volume identity metadata are saved separately in the
ignored `.local/swarm/rokorag-development.state.json`.
Fresh credentials are generated only when no conflicting application data or
untracked Swarm secrets exist. Existing installations require their saved state.
Secrets enter Swarm via standard input and are never written to the saved JSON.

## Daily development

To restart a running Swarm service without rebuilding or deploying the stack, run:

```powershell
uv run python scripts/restart.py
```

The menu lists services in the saved Docker context and offers a numbered **All**
choice. All requires confirmation and restarts services one at a time, waiting
for each to become ready. Completed one-time jobs and zero-replica services are
excluded. Use `--config PATH` for a different installation or `--timeout SECONDS`
to change the per-service readiness limit. Restarting interrupts active requests;
for example, restarting Docling ends conversions already running inside it.

To stop the Docker installation, run:

```powershell
uv run python scripts/stop.py
```

Choose **1** to scale Swarm services to zero while keeping their service
definitions, or **2** to remove the Swarm stack. Both choices wait for the Swarm
tasks to stop. Running Compose services in the installation namespace must be
stopped separately before these operations. The
script shows the Docker context, stack, and affected service count before
confirmation. Both choices preserve named data volumes and leave the Windows
Native Agent running. Active requests and indexing tasks are interrupted.

Start the installation again with `uv run python scripts/start.py`. This updates
the Swarm stack from the saved deployment configuration,
restoring configured replica counts or recreating removed services. `start.py`
may rebuild images or run pending deployment jobs if source or settings changed
while stopped. Both scripts accept `--config PATH` and `--timeout SECONDS`.
For unattended stopping, pass `--mode scale` or `--mode remove` with `--yes`.

The optional MCP service participates in the same build, update, status, and
health workflow. Set `settings.MCP_ENABLED` to `"true"` and select the authentication
mode described in [settings.md](../../../docs/reference/settings.md#mcp-search-service). Native single-user
mode searches active indexed folders with Native permission checks.
Unauthenticated development search is removed. Missing
or invalid values fail before deployment. Defaults leave MCP disabled. Enabled
MCP uses internal service DNS on port 8025 without publishing a host port.
With Native enabled, the same setting also provisions `mcp-tunnel-manager` and
`native-agent-tunnel-proxy`. Configure connections and Native-held runtime keys
through Administration → Chat clients; no tunnel key belongs in deployment JSON.
`scripts/deploy.py update --config <path>` supports
an installation with a custom settings/state pair. MCP source or dependency
changes trigger image rebuilding; `--rebuild` forces it. Setting MCP back to
`"false"` removes the service and disables backend authorized search on update.

```powershell
uv run python scripts/deploy.py update
uv run python scripts/deploy.py status
uv run python scripts/deploy.py plan
```

Use `uv run python scripts/deploy.py update` to update an existing deployment. Bare
`scripts/deploy.py` starts installation step selection. `--config <path>` on `scripts/deploy.py` selects another
settings file explicitly; each file has separate ignored state. Changing the
stack or Docker context of an existing installation is rejected rather than
silently reusing its state on another target.

Each run identifies its operation, environment (`settings.APP_ENV`), settings
file, Docker context, stack, and optional components. Installation starts at
step 1 without `--pairing-token`, checking for the Native Service before asking
about machine layout. Supplying `--pairing-token PATH` selects step 2 on the
Application Stack machine. Image checks explicitly report
whether cached images were reused or builds/pulls ran. Resource checks report
existing volumes/config files reused and any resources created. An unchanged
update explains that service definitions and completed setup jobs match the last
successful deployment, then verifies current health before returning success.

The app asks `Continue? Y/N [N]` after showing the target and intended preparation.
If services/jobs need deployment, it asks again after image preparation and shows
their names. Enter or N cancels; Y continues. Cancelling at the second prompt
retains prepared images/resources but leaves running services unchanged. An
unchanged update only asks the first question. `plan`, `status`, and `explain`
do not prompt. For unattended runs, explicitly use `scripts/deploy.py update --yes`; `--rebuild` and `--verbose` do not imply approval. EOF without
`--yes` fails with an actionable message. Deliberate cancellation exits 0.

Run `uv run python scripts/deploy.py update --rebuild` to force rebuilding images.
This explicitly rebuilds all locally built images and replaces their services,
including rerunning locally built migration jobs. Docker layer caching remains
enabled. Upstream-only services keep their existing images. New image references
ensure replacement even when a build produces identical contents; the next
ordinary update reuses those references and skips unchanged builds.

After deployment readiness and Native Agent checks pass, updates remove stopped
containers from retired tasks of this stack's ongoing services. This also runs
on an unchanged update. Running containers, one-time jobs, other projects, and
volumes are preserved. A failed deployment keeps its containers for diagnosis.

Image builds and pulls show brief progress messages without streaming Docker's
console output. Once images are ready, stack-deployment output streams directly
to the terminal.
Add `--verbose` to show Docker output during image preparation too, for example
`uv run python scripts/deploy.py update --rebuild --verbose` or
`uv run python scripts/deploy.py update --verbose`. This changes output only, not caching
or which images are rebuilt.
Readiness checks report state changes and repeat progress at least every ten
seconds, including elapsed time, pending services, health, and newly observed
task exits/failures. Three task exits/failures observed during a wait cause a
restart-loop error after at least sixty seconds. Historical failures from before
the wait are excluded. A slow startup can still use the ten-minute readiness
limit per stage; `scripts/deploy.py update --timeout SECONDS` overrides that limit.
Paused updates and failed one-time jobs report errors immediately. Failures return
exit code 1 through `scripts/deploy.py`.

The ignored `.local/swarm/` directory contains automatic installation state
(`rokorag-development.state.json`), the latest plan preview
(`development.state.preview.json`), the last successful deployment snapshot
(`stack.deployed.json`), and regenerable launcher build files under `build/`.
Keep the state file. The preview and build cache can be regenerated; the
deployment snapshot is a troubleshooting reference. Do not keep temporary test
scripts or migration backups in this directory.

Update hashes Dockerfile COPY inputs and build arguments, uses cached images
when unchanged, and versions rebuilt images by content. Shared application
images update all affected consumers. A Console-only change updates only the
Console; unchanged updates do not submit service changes. All services are
pinned to the selected node, so these locally built images need no registry.
Adding more Swarm nodes is rejected until image distribution and data placement
are configured.

The tool checks existing secret metadata, keeps credential versions and volumes,
runs a migration job only when its definition/image changed, updates changed
services, and waits for task convergence and configured health checks. Database
startup precedes application migrations. SigNoz's preparation and schema jobs
complete before its consumers start. Errors stop the update and leave its saved
state available for retry. Missing/replaced persistent volumes are reported
rather than silently treated as empty installations.

PyCharm debug settings remain service environment settings. The Console and API
use development images with the debugger launcher. Compose Watch/source sync is
not used by this workflow: edit, run update, and reconnect the debugger after a
service replacement. `plan` writes a non-secret stack preview; it does not build
images or change services.

## Secrets, configuration, and native trust

The services named `one-time-db-migrate`, `one-time-clickhouse-user-scripts`,
and `one-time-signoz-schema-migrator` run setup work and then stop. Their
containers should show `Exited (0)` after success, and their services show
`0/1` running replicas. A nonzero exit code means failure. They run again only
when their job configuration or image changes; ordinary updates reuse the
recorded successful completion.

Service configuration files are content-versioned Swarm configs. Prefer each
application's native secret-file interface. The paths and secret mounts are
explicit in `stack.template.json`:

RabbitMQ and SigNoz use pinned upstream images with small startup scripts mounted
as read-only Swarm configs. Their `x-rokorag-secret-script` mappings declare which
environment values the scripts read from Docker secrets before executing the
upstream entrypoint. Script changes replace service tasks without rebuilding the
images; existing data volumes and credentials are reused.

The custom `secret-entrypoint.go` is only a compatibility adapter for the remaining
environment settings. Each service that uses it must explain why in
`x-rokorag-secret-wrapper`; deployment rejects unexplained use. That annotation is
removed before sending the stack to Docker. Merely mounting a secret does not
cause an image to be wrapped. When a service gains suitable native file support,
replace its credential value setting with the documented file option, declare the
secret mount, and remove the annotation when no adapted settings remain.

The adapter reads mounted secrets at process startup, sets environment values and
execs the original application command. It does not pass passwords as command-line
arguments or maintain secrets during updates. Database URL password components
are escaped when constructed. Credential values are absent from Swarm service
specifications and rendered stack files. Provisioning pipes values into Docker
through stdin; Swarm supplies the files inside containers. No host secret files
are created by this mechanism.

Fresh installations generate credentials directly into Swarm. Deployment state
stores secret names and fingerprints, not passwords. Updates reuse those secrets.
Missing state or secrets must be restored; deployment does not rotate credentials
against existing application data. Native-derived DeploymentSecrets is not yet
implemented.

The single Envoy gateway holds the application certificate at runtime and connects
to Native over mutual TLS, using HTTP/2 for gRPC. Consumers reach the gateway over
HTTP/gRPC on the private native-access network. Setup/update checks Native health,
Agent information and source listing through the shared application path.

There are no per-service Native credentials or method permissions. See
[Native pairing](../../../docs/operate/native-pairing.md) for the trust boundary and recovery.

The canonical development topology is `stack.template.json`. Runtime updates
do not invoke Compose or load dotenv files. This template starts from the
existing service configuration, with Swarm service labels and restart/update
policies. See Docker's [stack deployment documentation](https://docs.docker.com/engine/swarm/stack-deploy/)
and Traefik's [Swarm provider documentation](https://doc.traefik.io/traefik/reference/install-configuration/providers/swarm/).

## Migration validation

The no-auth behavior in this historical validation record has been removed. All
installations now require Keycloak sign-in; see [identity setup](../../../docs/configure/administrator-sign-in.md).

Validated on the existing Docker Desktop development installation on 2026-09-07:

Model administration uses Console Pipeline Config. The Bifrost dashboard is not
published. Console requires sign-in for model administration.

Run `uv run python scripts/deploy.py engine` to select and save the Docker connection
without deploying services. It uses the same settings JSON selected by install/update
(or `--config PATH`), preserving the installation's other settings and state.

On a Windows host, the menu probes running WSL distributions using their local
Docker socket and lists reachable Linux engines with Swarm status and stack names,
alongside Docker contexts. A WSL selection is stored as `wsl_distribution` and
overrides `docker_context`. Commands use `wsl.exe --distribution NAME` with
`unix:///var/run/docker.sock`, bypassing SSH and the distribution's default context.
Stopped distributions are not started during discovery.

On macOS/Linux (including when running the installer inside WSL), selection uses
Docker contexts only. A saved WSL target requires Windows and is never silently
replaced by another engine. Start/stop/restart, status, GPU configuration and
deployment all reuse the saved target. For an existing installation, selection
checks saved volume identities before saving a different connection.

Interactive Windows installation offers the same menu when the saved connection
fails. `--yes` and `--plan` do not initiate that selection. Engine information queries
are bounded and reject Docker `ServerErrors`, even when Docker exits successfully,
so failed connections are not reported as Windows containers or a missing manager.
