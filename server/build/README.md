# Coordinated release build

**Before pushing to origin:** run the repository-root `scriptrunner.ps1` and
choose **All**; resolve failures before pushing. From `server`, run
`..\scriptrunner.ps1` (or `..\scriptrunner.ps1 -Category All`). It runs the standard
local pre-push checks and prints report locations and a failing exit code when a
category fails. Individual categories help during development. See the
[developer manual](../../docs/develop/developer-manual.md#before-pushing-to-origin) for
prerequisites and details. This menu does not change the build's own test gates.

## Sign a Native release

Install the Windows SDK SignTool and the matching Azure Artifact Signing Client
Tools on the build machine. Use an Azure identity assigned the **Artifact Signing
Certificate Profile Signer** role on your profile, and authenticate with
`az login`. Configure the Artifact Signing metadata JSON with your regional
endpoint, signing account name, and certificate profile name. Set these
environment variables to the corresponding local files:

- `ROKORAG_SIGNTOOL` points to `signtool.exe`.
- `ROKORAG_ARTIFACT_SIGNING_DLIB` points to `Azure.CodeSigning.Dlib.dll`.
- `ROKORAG_ARTIFACT_SIGNING_METADATA` points to the metadata JSON.

Build the Native ZIP with `build.ps1` or use one you already built. From the
repository root, run:

```powershell
.\server\build\sign-native.ps1 -ZipPath .\server\build\dist\rokorag-native-v1-win-x64.zip
```

The signer writes `rokorag-native-v1-win-x64-signed.zip` and
`rokorag-native-v1-win-x64-signed.zip.sha256` beside the original ZIP. It signs
the Native host, first-party Native DLLs, and packaged PowerShell scripts,
verifies their timestamped Authenticode signatures, and refreshes the manifest
hashes and ZIP checksum. The original ZIP stays available if you need to retry.
For publishing, put only the selected Native ZIP and its matching sidecar
alongside the Docker TAR and its sidecar in the prepared release directory.
[Microsoft Artifact Signing setup](https://learn.microsoft.com/en-us/azure/artifact-signing/how-to-signing-integrations)

See the [developer manual](../../docs/develop/developer-manual.md) for the build command,
all PowerShell options, and the release workflow.

To build and publish the remote release tag to GitHub Releases and public GHCR, or remove a release
with shared-image cleanup, see [Publish and remove releases](../../docs/release/publishing.md).
`release.ps1 Publish`, `Remove`, and `Audit` manage distribution; `build.ps1` builds
the prepared artifacts and `setup.sh` deploys them on a customer's server.

`scripts/build_release.py` builds both repositories and assembles two install archives
under `dist/`. `build.json` provides the build configuration. Paths in it
are relative to that file, never to the calling shell. Generated artifacts are
ignored by Git.

- `rokorag-native-VERSION-win-x64.zip`: copy to Windows; extract and run
  `setup.ps1` as Administrator. Includes Native, Windows setup/lifecycle helpers,
  and pairing scripts. No Docker images or Python application runtime.
- `rokorag-docker-VERSION-linux-amd64.tar`: copy to Linux; extract and run
  `sudo ./setup.sh`. Includes deployment tooling and, with `-bundleimages`,
  the complete runtime image archive. No Windows Native binaries.

Both artifacts include matching compatibility/source metadata and independent
file/archive checksums. Embedded images go only in the Docker artifact.

For the signed Windows Setup executable, use
[Build the Windows evaluation installer](../deployment/windows-installer/README.md).
The normal output is `server/build/dist/RokoRAG-Setup.exe`.

Builds print elapsed seconds for each major stage and a final timing summary,
including on failure. Image export, archive verification, and archive checksumming
are measured separately. Total elapsed time also includes preparation and temporary
file cleanup, so it may exceed the sum of the listed stages. Plan output is unchanged.

## Build locally

List all options with one short description per line without starting a build:

```powershell
.\build\build.ps1 -help
```

`-h` is an alias for `-help`. Use `-helpverbose` for detailed descriptions,
defaults, incompatible combinations, and examples. PowerShell's `-?` and
`Get-Help .\build\build.ps1 -Full` also show help. Build tools are not required to view it.

```powershell
.\build\build.ps1
```

To rebuild only the Native ZIP and its Windows service setup scripts:

```powershell
.\build\build.ps1 -nativeonly
```

This runs Native tests and framework-dependent publishing, then packages the Windows
setup helpers from the application repository. Docker, WSL, the registry and Go
are not invoked. Existing Docker tar archives and checksums are preserved; previous Native
ZIPs are replaced. `bundleImages` in configuration is ignored for this mode.
Do not combine `-nativeonly` with `-bundleimages` or `-registryonly`.
Use `-nativeonly -plan` to preview without building. Compatibility remains based
on source versions and protocol, so a Native-only build does not automatically
make a changed Native version compatible with an older Docker release.

To install all runtime images from the downloaded archive without a registry:

```powershell
.\build\build.ps1 -bundleimages
```

Alternatively set `"bundleImages": true` in `build/build.local.json`. The Python
builder accepts `--bundle-images` alongside `--publish` (which creates the ZIP
but does not publish images in this mode). `-plan` reports the selected mode.

This mode skips registry startup, trust configuration and image pushes. It exports
all runtime images, including CPU/GPU variants, secret adapters, and unmodified
upstream services, into `images/local-images.tar` inside the tar archive. Upstream images
are downloaded at build time using their pinned digests. Setup loads the archive
without pulling runtime images from Docker Hub or another registry.
Bundled images retain their repository names and version tags. RokoRAG builds use
`imageRepositoryPrefix` when configured (for example `docker.io/your-org`), just
as registry builds do; unconfigured development builds use `rokorag-build`.
Unmodified upstream images retain their upstream tags. Digest-only upstream
references receive the bundle's release version as a tag in the same repository.
The pinned source remains in the manifest. Image IDs are build provenance and
help verify exported content; setup does not compare them with Docker's local IDs.
The Docker release uses uncompressed tar with large streaming buffers, progress
updates, and a final SHA-256 calculated during writing. Windows still uses ZIP.
Packaging avoids a redundant full-payload verification read. This is
not a completely offline installer: system packages,
Python dependencies still require network access. GPU discovery may also download
a temporary probe image; it is separate from the application runtime images.

Extract the tar archive on the target and run setup normally (`bash setup.sh` on Linux).

```bash
mkdir -p rokorag-install
tar -xf rokorag-docker-VERSION-linux-amd64.tar -C rokorag-install
cd rokorag-install
sudo ./setup.sh
```
Setup uses the Docker repository and version tag (or pinned digest) recorded in
the release. Existing references are reused. Missing references are loaded from
the checksum-verified archive when bundled, or pulled from the registry otherwise.
The early Native gateway check follows the same rule. Use a new version tag for
changed image content; setup does not refresh a tag already installed locally.
`--image-repository-prefix` redirects RokoRAG-built images to the selected registry;
those overridden references are pulled rather than loaded from the original bundle.
Without an override, bundled deployment needs no development registry access.
The tar and extracted payload can be
large; allow space for both the extracted bundle and Docker's loaded images.

Bundled images currently require a single-node Swarm (one Linux Docker host,
with Native on Windows). Multi-node Swarms must use a registry build so workers
can obtain the images. Native-only installation does not load Docker images.

To bundle only images built by RokoRAG, run:

```powershell
.\build.ps1 -bundlerrimages
```

This includes our Dockerfile-built images and upstream images modified with our
secret-handling wrapper. Unmodified upstream images (such as Traefik, Docling and
the Native Envoy gateway) retain their pinned registry references and are pulled
during installation when missing locally. The build starts no registry and pushes
no images. The installer requires registry access for missing upstream images;
this is not a fully offline bundle. The single-node Swarm restriction still applies.
Use `-plan -bundlerrimages` to preview, or the Python CLI's `--bundle-own-images`.
This option overrides `bundleImages` in build configuration and cannot be combined
with `-bundleimages`, `-nativeonly` or `-registryonly`.

RabbitMQ and SigNoz use their pinned upstream images directly. Their startup scripts
are delivered as read-only Docker configs and read the existing Docker secrets before
starting the upstream application. Updating these scripts replaces the service tasks
without building or downloading new images. `-bundlerrimages` excludes both images;
`-bundleimages` includes their unmodified upstream images. Existing data volumes and
credentials are preserved when upgrading from the older adapter images.

The version defaults to a unique UTC timestamp. Use `-version dev-001` to name it
or `-plan` for a read-only artifact preview. Both commands prefer
`build/build.local.json` when present and otherwise use `build/build.json`.
By default this entry point builds current files in both repositories, including
uncommitted changes and untracked files that Git does not ignore. Deleted files
are omitted. Git-ignored local settings, credentials and build outputs are excluded.
The manifest labels this as a working-tree build and records snapshot hashes;
the source commit IDs are its baselines, not a claim of reproducible source.
Use `-committed` for commit-only builds. The Python CLI and CI remain commit-only
unless explicitly passed `--working-tree`.

The ZIP name and image tags identify a build; they do not set product versions.
Application version comes from `pyproject.toml`, and Native version comes from
the selected Native source's `Directory.Build.props` (`Version`). The manifest
records these as `sourceVersions`, separately from source commits and build label.
Native compatibility requires that source version and deployment protocol, ignoring
informational `+commit` metadata. Rebuilding unchanged source does not change this
requirement. Maintainers must bump the source version when the supported contract
changes. Artifact checksums still verify the exact files shipped in a bundle.

Leave `imageRepositoryPrefix` null for a local build. The builder automatically
starts a persistent development registry, generates TLS, installs Docker trust,
and continues without registry setup prompts. Its address and configuration
instructions are printed. The registry is anonymous and intended for a trusted
development network. `start-registry.ps1` is an optional troubleshooting command;
running it before building is unnecessary. See [registry details](registry/README.md).

Configure `nativeRepository` (currently `../../win-native`), an optional
`nativeRevision` (default HEAD), and optionally `imageRepositoryPrefix`. Do not put registry
passwords in this file. For an authenticated external registry, log in using the same Docker client/account
the builder uses. Native and application revisions are resolved to commit IDs;
commit-only builds use those revisions; the default PowerShell development build
uses snapshots of the current files instead.

Use an explicit registry and namespace, without `https://`, tags, or credentials:

| Destination | imageRepositoryPrefix |
| --- | --- |
| Automatically local Docker registry | `null` |
| Existing local registry | `registry.rokorag.test:5000/rokorag-dev` |
| Organization's modified build | `registry.example.com/team/rokorag` |
| Public Docker Hub | `docker.io/your-organization` |

For example, the local setting publishes images named
`registry.rokorag.test:5000/rokorag-dev/rokorag-fastembed:VERSION-cpu`.
The old `dockerHubNamespace` setting must be replaced with this full prefix.
Copy `build.json` to the ignored `build.local.json` for machine-specific settings
or supply another file with `-config PATH` to the PowerShell entry point.
An explicit image prefix always takes precedence and prevents automatic local
registry startup or trust changes for that external registry.
Deploying machines need registry access and their own login for private images.

The builder currently runs on Windows with Python 3.13, Go, a .NET 10 SDK
compatible with Native's global.json, and a Docker CLI targeting Linux containers.
The default `dockerCommand: ["docker"]` uses your current Docker context and
environment. This can target Docker Desktop, a WSL engine, or a remote Linux
engine. No particular context name, Windows username, or temporary directory is
required. To select a context explicitly, set
`"dockerCommand": ["docker", "--context", "your-context"]`.

Alternatively invoke the Docker CLI inside an existing WSL distribution (replace
the example distribution with yours):

```json
"dockerCommand": ["wsl.exe", "--distribution", "Ubuntu-24.04", "--exec", "docker"]
```

Windows build paths are translated through that same distribution's `wslpath`.
Build contexts, copied test binaries, and exported image archives use client-side
paths. Launcher tests are copied into temporary containers and do not require the
Docker engine to mount the Windows filesystem. Temporary test containers are
removed on completion or failure.

For a remote or restricted engine, configure `imageRepositoryPrefix` to a registry
that the engine and deployment machines can reach, and authenticate with the
configured Docker client. Automatic development-registry setup requires permission
to create containers and volumes and install trust on the engine host; it is not
a prerequisite when an explicit registry is configured. Native compilation and
tests still require a Windows build host; selecting a Linux engine does not change
that requirement.
The build requires ample disk/network capacity for all images and cached models;
the deployment machine does not need these build tools.

```powershell
# Inspect the complete CPU/GPU/optional-service artifact catalog; no build/push.
uv run python build/scripts/build_release.py --version 0.1.0 --plan

# Build Native, launcher, and images; publish images; create the install ZIP.
uv run python build/scripts/build_release.py --version 0.1.0 --publish
```

Use a unique version and pin `--native-revision COMMIT` for reviewed releases.
`--app-revision COMMIT` also selects application source. A completed ZIP with the
same name is never overwritten. Failed image publication produces no install ZIP;
some images may already have been pushed, so rerun deliberately with the same
source inputs. The `--publish` option explicitly authorizes writes to the configured registry.

The build runs Native Release tests and publishes `win-x64` framework-dependent output
without trimming. It cross-compiles the Linux amd64 launcher, builds every image
recipe from the shared artifact catalog (including CPU/GPU FastEmbed), deduplicates
identical recipes, and publishes secret-adapter images too. Unmodified upstream
images retain their pinned upstream digest. Application/Console use release
Dockerfiles, not IDE debug images. Runtime configuration is not baked into images.

The ZIP contains setup.ps1/setup.sh, Native, runtime/deployment files, and
release-manifest.json. The manifest records both source revisions, file checksums,
service/variant image digests, and validation status. It never includes signing
keys, credentials, pairing tokens, source-control directories or local build
outputs. Build tooling, Dockerfiles and Go source are excluded. Runtime Python
modules are retained because deploy.py still runs under Python/uv.

CPU/GPU images can be built without GPU hardware. The manifest explicitly records
GPU execution validation as not run. A published ZIP still needs one-machine
Windows, two-machine Windows/Linux, and real GPU acceptance testing. Its checksum
detects corruption; verify release provenance before trusting downloaded code.

CI uses the same command on a dedicated `rokorag-build` Windows self-hosted runner
with a Linux Docker engine accessible via the Windows Docker CLI. Set repository
variable IMAGE_REPOSITORY_PREFIX.
For authenticated publication set REGISTRY_LOGIN_SERVER (e.g. `docker.io` or
`registry.example.com:5000`) and secrets REGISTRY_USERNAME/REGISTRY_TOKEN. The
login server must match the host in the prefix. Omit REGISTRY_LOGIN_SERVER only
for an unauthenticated registry or a runner with separately managed credentials.
The runner's Docker engine needs network access and CA trust for a private registry.
Native is built from `win-native` in the same monorepo checkout as the server.
CI uploads the Windows ZIP, Linux TAR and
checksum with provenance; it does not create a public GitHub Release automatically.

Bundled-image builds require Docker's platform-aware image inspect/save support.
They export only `linux/amd64`, record the selected platform identity, and verify
the exported configuration and every referenced layer by size and SHA-256 before
publishing a release. Validation streams the archive without extracting another
copy; it reports progress while reading large bundles. Missing content is a build
failure, not an installer platform mismatch. An incomplete local upstream image
is pulled again by its pinned digest once. If Docker still cannot export it, use
a healthy build image store; rerunning installation cannot repair that archive.

### Runnable images that cannot be exported

The switch from bundling only locally built images to bundling upstream images
also exercises Docker's export path for those upstream images. Docker's
containerd store can have unpacked filesystem snapshots but lack a compressed
registry layer blob. Inspection and execution can succeed while `save` either
omits content or reports that the platform is unavailable. Repeating `docker pull`
can report "up to date" without fetching the missing blob. See
[Moby's missing-content fix](https://github.com/moby/moby/pull/53615).

On the verified WSL Ubuntu build engine using `/run/containerd/containerd.sock`
and namespace `moby`, the SigNoz collector was missing compressed layer
`sha256:6e909acdb790c5a1989d9cfc795fda5a246ad6664bb27b5c688e2b734b2c5fad`.
Fetching content without unpacking repaired export on that same engine:

```powershell
wsl -d Ubuntu-24.04 -u root --exec ctr --address /run/containerd/containerd.sock -n moby content fetch --platform linux/amd64 docker.io/signoz/signoz-otel-collector@sha256:6d1a59bc553e041014597eff0970608948c5c7447aaa984c4d109f2bc9f4062c
```

This downloads missing content without removing images, snapshots, or application
data. Do not run it against an assumed containerd socket/namespace on another
engine (particularly Docker Desktop or a remote engine); verify that engine's
configuration first. Keep archive validation enabled after recovery. A complete
export, successful load, and `--help` execution of the collector were verified
on the original WSL engine after this repair. No second Docker daemon is needed.
