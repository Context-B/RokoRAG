# Coordinated release build

For the repository-root build commands, target outputs, and signing options, see [Build a release](../../docs/develop/developer-manual.md#build-a-release).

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

The root command `.\build.ps1 native` signs automatically. To sign an existing unsigned ZIP separately, run:

```powershell
.\server\build\sign-native.ps1 -ZipPath .\server\build\dist\native\rokorag-native-v1-win-x64.zip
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
  `sudo ./setup.sh`. Includes deployment tooling and the manifest that pins
  each runtime image to its registry digest.

Both artifacts include matching compatibility/source metadata and independent
file/archive checksums.

For the signed Windows Setup executable, use
[Build the Windows evaluation installer](../deployment/windows-installer/README.md).
The signed installer with embedded Help is written to `server/build/dist/wslc/`. Use `-ExcludeHelp` to embed a local **No help** page. See [Package and publish WSLC Help](../../docs/develop/developer-manual.md#package-and-publish-wslc-help).

Builds print elapsed seconds for each major stage and a final timing summary,
including on failure. Image export, archive verification, and archive checksumming
are measured separately. Total elapsed time also includes preparation and temporary
file cleanup, so it may exceed the sum of the listed stages. Plan output is unchanged.

## Build locally

Complete the [developer registry runbook](../../docs/develop/image-registries.md) before building. Use the [build menu and configuration guide](../../docs/develop/developer-manual.md#build-a-release) to select a target. Development pushes use the writable repository override; the release retains its canonical production references. Use a distinct release label for each build.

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
