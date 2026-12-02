<!-- doc: id=release.building; audience=maintainers; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Building release bundles

This page is for maintainers who build RokoRAG releases. To install a release,
see [Install RokoRAG](../install/install.md). To publish one, see
[Publish and remove releases](publishing.md).

## What a release contains

The coordinating [builder](../../server/build/README.md) builds from one monorepo
checkout. From the repository root, `.\build.ps1 docker-win` creates a signed
Windows Native ZIP under `server/build/dist/native` and a Linux server TAR under
`server/build/dist/docker`, each with a SHA-256 file. By default the TAR bundles
RokoRAG-built and modified images. Use `-UseRegistry` to push images to the
configured registry. See [Build a release](../develop/developer-manual.md#build-a-release)
for the other targets.

The Native ZIP contains `setup.ps1`, framework-dependent Native under
`native/win-x64/`, Windows setup and lifecycle helpers, and pairing scripts. The
Linux TAR contains `setup.sh`, deployment tooling, runtime Python modules and
templates, the documentation bundle `docs/rokorag-docs.md`, and optionally bundled
images. Both include `release-manifest.json` with matching compatibility metadata.
They exclude build tools, Go source and Dockerfiles. Linux setup installs Python
3.13 and uv for `deploy.py`. Native needs neither a .NET SDK nor a separately
installed .NET runtime.

`release-artifacts.json` on a GitHub release is the inventory used for support and
lifecycle management, not an installer. A **Draft** release is for maintainer
review. With private GHCR images, an installing Linux host needs its own registry
credentials and package read access. A Linux TAR without bundled images downloads
its container images during setup.

## Artifact selection and compatibility

Native's source product version comes from `Directory.Build.props`. The builder
records source commits, the required Native version and the deployment protocol in
`compatibility`, which currently requires an exact release match. Local
installation checks executable integrity and the running Agent's authenticated
capability response. Setup, update and repair query `/pairing/v3/version` over TLS
pinned to the pairing code or the saved Native identity, without a client
certificate; this grants no pairing authority. Missing version support, a wrong
certificate, a mismatched release or an unsupported protocol blocks deployment.

The manifest records the source commits, file checksums and exact image digests
for every service, including optional observability and MCP services. FastEmbed
and Docling have CPU and GPU variants. Shared workers and identical upstream
images reuse artifacts. Secret-file adapter layers are built into their release
images.

Deployment selects artifacts after resolving the machine's processing settings.
Release installation, update and repair load bundled images or pull registry
images; a missing artifact or changed base-image setting never triggers a build.
`--rebuild` is rejected for release bundles. Source checkouts keep the
development build path. Do not edit files in an installed release: their
checksums are verified on later runs. Pairing identities, secrets, runtime trust
and volumes are deployment state, not release contents.

## Build

From the repository root, to bundle every runtime image, build with
`./build.ps1 docker-win -bundleimages`. The Linux TAR then includes all runtime images,
including upstream services and CPU/GPU variants. Setup verifies the archive and
the loaded image identities. Retries reuse matching images and skip importing the
archive again. This supports one Docker node; prerequisites, Python packages and
optional GPU probe downloads still need network access.

For a smaller archive containing only RokoRAG-built and secret-adapted images, use
`./build.ps1 docker-win -bundlerrimages` (Python: `--bundle-own-images`). Unmodified
upstream images keep their pinned references and are pulled during deployment if
not cached, so the target needs registry access. The two switches are mutually
exclusive. Configure `build/build.json` and log in to the selected registry first.

RabbitMQ and SigNoz run pinned upstream images with read-only startup scripts
supplied as Docker configs. The scripts read the existing Docker secrets and run
the normal upstream startup commands. Updating a script replaces tasks without a
new image; data volumes and credentials are preserved.

For local development, leave `imageRepositoryPrefix` null and run
`./build.ps1 docker-win -UseRegistry`. A development registry and Docker certificate trust are
managed automatically, with no login prompts. Development Linux bundles carry its
public certificate and endpoint; deployment installs that certificate in the target
Docker engine before pulling images. The target must be able to reach the build
machine's advertised registry address.

```powershell
uv run python build/scripts/build_release.py --version 0.1.0 --plan
uv run python build/scripts/build_release.py --version 0.1.0 --native-revision COMMIT --publish
```

The default PowerShell development build includes current Git-visible
working-tree files and labels the manifest accordingly. Use `-committed` for
Git-archive builds; the Python CLI and CI use commits unless `--working-tree` is
supplied. A failed publish may leave some images in the registry, but no platform
bundle is created until every artifact is available. Use a new version for each
release.

The Windows CI builder runs the same coordinator, uploads the platform archives and
checksums, and generates GitHub build provenance. It does not create a public
GitHub release; see the builder README for runner and credential setup.

## Verification and current limits

Verify download provenance before running setup. For CI artifacts:

```powershell
gh attestation verify ./rokorag-native-VERSION-win-x64.zip --repo Context-B/RokoRAG --signer-workflow Context-B/RokoRAG/.github/workflows/release.yml --source-digest COMMIT
```

The checksum detects corruption; it does not authenticate a release. Local builds
have no GitHub attestations. The manifest validates bundled file integrity and pins
Docker images, but does not replace trusted release provenance.

Initial targets are win-x64 Native and linux/amd64 containers. macOS and WSL
installation are deferred. GPU execution needs separate hardware validation; the
manifest records it as not run even when image builds succeed. Native unit tests
run during the build. Clean Windows-service and Linux-host acceptance tests are
still required before a release is declared validated.
