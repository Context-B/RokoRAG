# Coordinated installation releases

## Download the installers

Use the GitHub **Releases** page and expand **Assets**. Download the matching
`rokorag-native-VERSION-win-x64.zip` for the Windows Native host and
`rokorag-docker-VERSION-linux-amd64.tar` for the separate Linux server host.
Download their `.sha256` files to verify the archives. Install Windows first,
then use its pairing code during Linux setup; see [Platform setup](platform-setup.md).

GitHub also lists **Source code (zip)** and **Source code (tar.gz)** on Releases
and under **Tags**. Those are source snapshots for developers, not the prebuilt
installation bundles. `release-artifacts.json` is the release inventory used for
support and lifecycle management, not an installer.

A **Draft** release is still for maintainer review. With private GHCR images,
the Linux installation machine needs its own registry credentials and package
read access. The small published Linux TAR contains deployment files; it downloads
its container images separately and is not an offline image bundle.

## Bundle contents

The coordinating [builder](../../server/build/README.md) consumes the monorepo source (CI uses one checkout for server and Native). It publishes prebuilt application images
to the configured registry and creates two archives in `build/dist`, each with a SHA-256 file:
`rokorag-native-VERSION-win-x64.zip` for Windows and
`rokorag-docker-VERSION-linux-amd64.tar` for Linux.

The Native ZIP contains `setup.ps1`, framework-dependent Native under `native/win-x64/`,
Windows setup/lifecycle helpers, and pairing scripts. The Docker tar archive contains
`setup.sh`, deployment tooling, runtime Python modules and templates, and optional
bundled images. Both include `release-manifest.json` with matching compatibility
metadata. They exclude build tools, Go source and Dockerfiles.
Linux setup installs Python 3.13 and uv for deploy.py. Native needs neither a .NET SDK nor a separately installed
.NET runtime. Docker runs on the separate Linux host.

## Routine start, stop, restart, and reset

To uninstall Native, run `uninstall.ps1` from the Native ZIP or
`C:\Program Files\RokoRAG\uninstall.ps1` in Administrator PowerShell. After
confirmation, it removes the managed service, installed Native binaries (including
older release copies), installer-owned firewall rules and the legacy firewall
monitor task if present. It preserves Native identity/CNG keys, pairing data,
the runtime account, and installer files for reinstall. It does not delete Linux
Docker data or reset pairing; this is an uninstall, not a factory reset.

The Docker bundle includes `start.sh`, `stop.sh`, `restart.sh`, and `reset.sh`;
the Native bundle includes Windows `.ps1` counterparts. Setup installs permanent Linux entry points under
`/opt/rokorag/`, referencing the installed runtime rather than the extracted Linux TAR.
For example, run `sudo /opt/rokorag/stop.sh`, then `sudo /opt/rokorag/start.sh`.
They use `/var/lib/rokorag/installations/rokorag/settings.json` and do not run the
setup questionnaire or install prerequisites.

Linux stop saves replica counts and scales application services to zero, retaining
data, images, and pairing. Repeated stops preserve the original counts. Start
restores those counts and waits for readiness, without deploying new images or
asking for pairing. Credential maintenance is deferred while stopped. Restart
rolls the running application services without a selection menu. Reset delegates
to factory reset and still requires typing the installation-specific confirmation;
it permanently deletes the scoped Docker installation data.

Start refuses missing or replaced services instead of guessing their configuration.
After explicitly removing the stack with `scripts/stop.py --mode remove`, use
`scripts/deploy.py update --config <saved-settings>` to redeploy it. Routine stop
does not remove the stack. Missing credentials or failed readiness require repair;
start does not silently launch setup.

On Windows, elevated `start.ps1`, `stop.ps1`, and `restart.ps1` control the installed
`RokoRAGNativeAgent` Windows service. Permanent entry points are installed in
`C:\Program Files\RokoRAG`. They need no Python environment. Docker lifecycle
commands run on the Linux Docker host; Windows `reset.ps1` reports this requirement
and never deletes Native identity or resets the remote Docker installation.

## Artifact selection

Native's source product version comes from `Directory.Build.props`. The builder
records source commits, required Native version and deployment protocol in `compatibility`.
Initially compatibility requires an exact release match, not merely a newer
version. Local installation checks both executable integrity and the running
Agent's authenticated capability response. Split-machine installation and
setup/update/repair query `/pairing/v3/version` over TLS pinned to the enrollment
package or saved Native identity, without a client certificate.
This grants no pairing authority. Missing version support, a wrong certificate,
an old/newer mismatched release or an unsupported protocol blocks deployment.
Use matching bundles on both machines; old bundles need rebuilding to gain this
metadata. Source-development deployments retain their protocol/capability checks.

The manifest records the source commits, file checksums and exact image digests.
All services are covered, including optional observability and MCP services.
FastEmbed and Docling have CPU and GPU artifact variants. Shared workers and identical upstream images reuse artifacts.
Secret-file adapter layers are already built into their release images.

Deployment selects artifacts after resolving the machine's processing settings.
Release installation/update/repair loads bundled images or pulls registry images; no missing artifact or
changed base-image setting can trigger a build. `--rebuild` is rejected for release
bundles. Source checkouts retain the existing development build path.

Release settings and state belong in the platform's permanent installation
directory (see [platform setup](platform-setup.md)). Do not edit
the immutable bundled files: their checksums are verified on subsequent runs.
Pairing identities, secrets, runtime trust and volumes are deployment state, not
release contents. Run the same release version on both sides of a split install.

## Build and publish

For installation from a download, build with `.\build\build.ps1 -bundleimages`.
The Docker tar archive includes all runtime images, including upstream services and CPU/GPU
variants. Setup verifies the archive and loaded image identities, with no runtime
image pulls. Retries reuse matching images and skip importing the archive again.
This supports one Docker node; prerequisites, Python packages, and optional GPU
probe downloads still require network access. Existing bundles must be rebuilt to
include upstream images.

Configure `build/build.json` and log into the selected registry with the build transport.
For a smaller archive containing only RokoRAG-built and secret-adapted images, use
`.\build\build.ps1 -bundlerrimages` (Python: `--bundle-own-images`). Unmodified
upstream images keep their pinned references and are pulled during deployment if
not cached. This needs registry access on the target and remains single-node Swarm
only. No build registry or image publishing is required. Use `-bundleimages` instead
when all runtime images must be included. The two switches are mutually exclusive.

RabbitMQ and SigNoz run pinned upstream images with read-only startup scripts supplied
as Docker configs. The scripts read the existing Docker secrets and execute the normal
upstream startup commands. A script update replaces tasks without requiring a new image;
data volumes and credentials are preserved. These images are pulled when needed with
`-bundlerrimages`, and included unmodified with `-bundleimages`.

For local development, leave `imageRepositoryPrefix` null and run
`.\build\build.ps1`. A development registry and Docker certificate trust are
managed automatically, with no login prompts. Development Docker bundles include its public
certificate and endpoint; deployment installs that certificate in the target
Docker engine before pulling images. The target must be able to reach the build
machine's advertised registry address. External registry bundles do not carry
this development trust configuration.

```powershell
uv run python build/scripts/build_release.py --version 0.1.0 --plan
uv run python build/scripts/build_release.py --version 0.1.0 --native-revision COMMIT --publish
```

The default PowerShell development build includes current Git-visible working-tree
files from the monorepo and labels the manifest accordingly. Use `-committed`
for Git-archive builds; the Python CLI and CI use commits unless `--working-tree`
is explicitly supplied. Publishing may leave
some images in the registry if a later step fails, but no completed platform bundle is
created until all artifacts are available. Use a unique version for a new release.

The dedicated Windows CI builder invokes the same coordinator, uploads its platform archives and
checksums, and generates GitHub build provenance. It does not automatically create
a public GitHub Release. See build/README.md for runner and credential setup.

## Verification and current limits

Verify download provenance before extracting/running setup. For CI artifacts:

```powershell
gh attestation verify .\rokorag-native-VERSION-win-x64.zip --repo Context-B/RokoRAG --signer-workflow Context-B/RokoRAG/.github/workflows/release.yml --source-digest COMMIT
```

The checksum detects corruption; it does not authenticate a release. Local builds
do not have GitHub attestations. The manifest validates bundled file integrity
and pins Docker images, but is not a substitute for trusted release provenance.

Initial targets are win-x64 Native and linux/amd64 containers. macOS and WSL
installation are deferred. GPU execution requires separate
hardware validation; the manifest records it as not run, even if image builds
succeed. Native unit tests run during the build. Clean Windows-service/Linux-host acceptance tests are still required before declaring a
release validated. Windows setup registers the service. Native readiness, trust bootstrap and
authenticated pairing remain required.
# Override the installation image repository

The bundle records the build registry by default. To pull its built images from
a different reachable address or mirror, run:

```bash
./setup.sh --image-repository-prefix "registry.example.com:5001/rokorag-dev"
```

Setup saves `image_repository_prefix` in the installation settings for subsequent
runs. Image names and immutable digests are preserved, including CPU/GPU variants
and secret adapters. Unmodified upstream images keep their original locations.
The destination registry must contain the same images at those digests. Omit the
flag to retain a saved override; remove the setting to return to bundle defaults.

When the registry host changes, setup does not install the old host's bundled TLS
certificate. Configure trust and any required login on the target Docker engine;
the certificate must cover the new hostname. No TLS verification is disabled.
# Windows Native installation path

Windows setup runs the Native service from
`C:\Program Files\RokoRAG\Native\RokoRAG.Agent.Host.exe`. Legacy `releases` directories are removed during installation; service registration and installer-owned firewall rules
use this stable executable path. Setup stops an installer-managed service when
updating or moving it from an older release path, stages and verifies the new
Native files, replaces the installed binaries, and restarts the service. A
foreground development process must still be stopped by its operator.

Native identity and application data remain under `C:\ProgramData\RokoRAG\WinAgent`;
updating binaries does not reset pairing. Setup detects Windows Firewall and asks
whether to configure access or leave firewall management to the administrator.
When authorized, it reconciles its two
inbound TCP rules (7444/7446) for the installed executable on all Windows network
profiles, without a profile questionnaire. Pairing and authentication remain
mandatory. Organizational blocking policies may still require administrator action.
## Docling runtime and persistent models

Document conversion uses pinned upstream Docling Serve CPU or GPU images directly.
Setup selects the variant from the Docling device choice, independently of FastEmbed.
Our admission wrapper, logging helper and model-path configuration are versioned
Swarm configs. Upstream baseline models remain in the image; picture classification
and chart extraction are disabled in RokoRAG requests. Old picture-classification
settings are ignored, and existing indexed text is not rewritten.

Audio is a separate optional service. New installs default to audio disabled;
upgrades with no saved audio choice ask explicitly. For unattended upgrades, set
`settings.DOCLING_AUDIO_ENABLED` to `"true"` or `"false"` before running setup.
Enabling audio selects its matching CPU/GPU image and prepares Whisper tiny
(about 72 MiB). Disabling it omits the service and rejects audio inputs explicitly.
The audio image adds pinned Whisper dependencies and FFmpeg, but downloads no weights.

Models live under `/var/lib/rokorag/models/<model-id>/<revision>`, outside release
directories and application data volumes. Upgrades and normal reset operations
do not delete this cache. `shared/docling-models.json` records reviewed sources,
revisions, licenses, exact file sizes and SHA-256 hashes. Setup prepares the 8.6 MiB
Latin OCR supplement once. English and Chinese OCR use upstream's baseline files.

Code and formula understanding share one approximately 611 MiB CodeFormulaV2
download. Enabling either in Pipeline Config saves a durable request; the model
worker prepares it in the background. The Console shows download/verification
status and failures, with automatic retry every 30 seconds. Processing that requests
these features waits for readiness instead of silently dropping them. The existing
GPU requirement remains. Turning a feature off retains its verified download.

Downloads use per-model locks, resumable staging files, checksum verification and
atomic directory publication. A model is not usable before its readiness marker is
published. An incomplete published revision is retained with an `.invalid-...`
suffix only after a verified replacement is available; no other revisions are removed.
Runtime model views retain upstream files and link external revisions;
conversion does not fetch optional weights. The model worker has no Docker socket
or Native enrollment credential. Its only host write mount is the model cache.
For disconnected installation, copy a verified model cache from a connected Linux
host in addition to the full image bundle; the image archive does not contain these
external model files. Preserve the revision directories and readable permissions.

Before image acquisition, setup prints and saves `resources.plan.json` beside the
installation state. It lists selected images, their services, cache actions, known
sizes, and required model downloads. Replicas share image resources. Disabled audio,
MCP and observability services are excluded. Unknown image sizes are labeled; the
displayed known storage subtotal is not a complete disk-space minimum. Shared layers
can reduce it, while download/extraction staging adds space.

A complete bundled image archive remains an all-variants artifact. If an import is
needed, Docker loads the whole archive, including unselected GPU/audio images, and
setup reports that explicitly. Registry installations fetch only selected images.
Per-image offline packs are not implemented in this change.
