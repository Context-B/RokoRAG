# RokoRAG developer manual

## Before pushing to origin

Run `scriptrunner.ps1` at the repository root and choose **1. All**. Resolve
failures before pushing to origin. From this manual's usual `server` directory:

```powershell
..\scriptrunner.ps1
# Noninteractive equivalent:
..\scriptrunner.ps1 -Category All
```

The menu groups Python/coverage (which also checks every relative link in the
repository's Markdown files), isolated PostgreSQL, Native .NET, desktop
Go/packaging, Linux launcher and backup tests. Individual categories are available for
iteration; only **All** establishes a full local pre-push pass. It tests your
current working tree, including uncommitted changes. Rerun after changing code.

Use Windows PowerShell 5.1 or PowerShell 7 with uv, Go (the version required by
the desktop module), the .NET SDK compatible with `../../win-native/global.json`, and
a running Docker engine for Linux containers. The runner synchronizes the server's
locked test/MCP dependencies using uv; unrelated installed extras are retained.
Initial dependency and image downloads may require network access.

Failures and missing prerequisites produce a nonzero exit code. **All** continues
independent categories so you get a complete summary. Console output, coverage,
JUnit/TRX reports, and `summary.json` are saved under `../../server/.local/pre-push`.
Inherited live-test opt-ins are cleared for the run and restored afterward;
PostgreSQL uses its own disposable container. Existing prerequisite-gated skips
are listed in the logs. Live identity, external-service, and installation
acceptance remain separate. A local pass does not guarantee hosted Linux CI will
pass. No Git hook is installed, and local build behavior is unchanged.

For automation, `-Category` accepts `All`, `Python`, `Postgres`, `Native`,
`Desktop`, or `Launcher`. Paths are resolved from the script, so it can be invoked
from another working directory. See [PostgreSQL testing](postgres-testing.md) for
database-runner diagnostics.

Public service URL definitions and normalization live in `shared/public_urls.py`.
Add or change managed base paths there, then use its resolver and `child_url` helper
instead of constructing service addresses in consumers. `shared/ingress.py` retains
compatibility exports. Managed settings persist the ingress profile, while loading
and rendering derive the environment values. Keep internal endpoints and per-client
tunnel origins separate. Test generated URLs, navigation and Traefik rules together.

This manual covers building installers and managing customer releases. For a
development installation, start with [Getting started](../install/install.md).

All PowerShell examples below run from the repository's **`server` directory**.

## Database search performance

See [Database search indexes](../operate/search-indexes.md) for automatic index builds,
administrator controls, timing measurements and read-only query-plan diagnostics.
Deploying this change builds indexes from stored vectors without reparsing or
re-embedding documents.

## Identity setup

Normal server setup creates the initial standalone Keycloak administrator by asking
for username, email and a hidden password with confirmation. Existing accounts and
federation configuration are preserved. See [Administrator sign-in](../configure/administrator-sign-in.md)
for upgrade and retry behavior. Tests inject authenticated sessions; there is no
deployable no-auth or document-permission bypass.

## Build

`build.ps1` builds the Windows Native application and Linux Docker images, runs
the build's validation checks, and packages the installers. A normal registry build
also pushes images to the configured registry. It does **not** create a GitHub
Release; that is the separate Publish command described under [Release](#release).

### Prerequisites and configuration

Release builds also compile the Claude Desktop bridge for Windows x64 and ARM64
from `../../clients/claude-desktop` at the same application revision. The Console image
contains those binaries and the extension version from `clients/claude-desktop/VERSION`.
The local setup wizard packages them with the installation's HTTPS endpoint at
download time; no compiler, registry download, or credentials are needed at runtime.
Working-tree builds include the desktop source fingerprint in release provenance.
Increase the extension VERSION when changing the bridge or bundle behavior.

Use Windows with Git, PowerShell, Python 3.13, uv, Go, a .NET 10 SDK compatible with
Native's `global.json`, and Docker CLI connected to a Linux Docker engine. The engine
can be Docker Desktop or a remote Linux host. Prepare the server's Python environment
using the development setup instructions; the build launcher uses `uv run --no-sync`
and does not install missing project dependencies for you.

The build needs both application and Native source checkouts. By default,
`build/build.json` locates Native at `../../win-native`, relative to that JSON file
(the repository-root `win-native` directory). Set `nativeRepository` to the actual
relative location of your Native checkout if different.

For machine-specific configuration, copy the defaults once:

```powershell
Copy-Item ./build/build.json ./build/build.local.json
```

Edit the local copy; it is ignored by Git. The launcher prefers `build.local.json`
when present, otherwise `build.json`. `-config PATH` selects another configuration.

| Setting | Purpose / default |
| --- | --- |
| `nativeRepository` | Native source checkout; relative to the configuration file. |
| `nativeRevision` | Native revision for committed builds; defaults to `HEAD`. |
| `imageRepositoryPrefix` | Registry and namespace, such as `ghcr.io/context-b`. With `null`, a normal build starts the local development registry and configures its TLS trust. |
| `bundleImages` | Whether to include all runtime images in the Linux archive; defaults to `false`. |
| `dockerCommand` | Docker command argument array; defaults to `["docker"]`, using the active Docker context. |

Do not store registry credentials in this file. Authenticate the Docker client to
an external registry before building. See the [build reference](../../server/build/README.md)
for Docker context and WSL configurations.

### Commands and options

Preview, then build with the defaults:

```powershell
./build/build.ps1 -plan
./build/build.ps1
```

| Option | Behavior |
| --- | --- |
| `-config PATH` | Read the specified build configuration. |
| `-version LABEL` | Choose the build label used in installer names and image tags. Default: `dev-YYYYMMDD-HHMMSS` in UTC. Labels must be safe Docker tags/file names, at most 64 characters. |
| `-plan` | Preview the selected sources, image recipes and outputs without building or publishing them. |
| `-committed` | Build committed source instead of current working-tree files. Uses application `HEAD` and the configured Native revision. |
| `-bundleimages` | Include all runtime Docker images, including upstream images, in the Linux archive. Skip registry startup and image pushes. |
| `-bundlerrimages` | Include only RokoRAG-built images and images modified with our secret adapter. Missing unmodified upstream images are pulled during installation. Overrides configuration `bundleImages`. |
| `-nativeonly` | Test, publish and package only Windows Native. Docker and Go are not required or invoked. |
| `-registryonly` | Prepare the development registry, or report the explicitly configured registry, without building installers. |

The default PowerShell build includes uncommitted changes and untracked files that
Git does not ignore, from both source checkouts. Git-ignored files are excluded.
Manifests record source snapshot hashes and baseline commits. Use `-committed` when
the build must correspond to committed sources. Build labels do not change the
application version in `pyproject.toml` or Native's version in `Directory.Build.props`.

Examples:

```powershell
# Name a build of the current files.
./build/build.ps1 -version trial-001

# Preview and build committed sources with only our images bundled.
./build/build.ps1 -committed -bundlerrimages -version trial-002 -plan
./build/build.ps1 -committed -bundlerrimages -version trial-002

# Bundle all runtime images, or rebuild only the Windows installer.
./build/build.ps1 -bundleimages
./build/build.ps1 -nativeonly
```

Choose only one of `-bundleimages` and `-bundlerrimages`. Neither can be combined
with `-nativeonly` or `-registryonly`; those two options also cannot be combined.
Native-only builds ignore configuration `bundleImages`. Use `-registryonly` on its
own: combining it with `-plan` still selects registry preparation.

RabbitMQ and SigNoz are unmodified upstream images and are excluded by
`-bundlerrimages`. Keycloak, Docling audio and Bifrost remain custom images. Bundled
image deployment currently requires single-node Swarm. Even a full image bundle
can need network access for system/Python packages and model downloads.

### Outputs and testing

Outputs are written to `build/dist/`:

| File | Use |
| --- | --- |
| `rokorag-native-LABEL-win-x64.zip` | Windows Native installer; extract and run `setup.ps1` as Administrator. |
| `rokorag-docker-LABEL-linux-amd64.tar` | Linux deployment tooling, with images when requested; extract and run `sudo ./setup.sh`. |
| Matching `.sha256` files | Checksums of the installer archives. |

**A new build removes previous generated installer archives and checksum files from
`build/dist/`.** Copy any tested build you intend to keep to a separate directory
before rebuilding. Native-only builds replace previous Native archives but preserve
Docker archives. Publish runs its own complete build from the remote release tag.

The coordinating build runs Native tests and launcher validation. These do not
replace installation acceptance testing: install the prepared artifacts, check the
services and exercise the features needed by the customer before publishing.

## Release

Use `build/release.ps1` to **Publish**, **Remove**, or **Audit** releases. Deploy means
installing RokoRAG on a server; it is separate from release management.

GitHub Releases contains the installers, checksums and `release-artifacts.json`.
Public GHCR packages contain RokoRAG images. Unmodified upstream images retain
their original pinned registry references. The release manifest identifies exact
image digests; multiple releases can share the same images.

### Maintainer setup

Install GitHub CLI (`gh`) and authenticate it to the release repository. The account
needs release and repository-write permissions, plus access to publish and delete
GHCR package versions. Authenticate Docker to `ghcr.io` using password-stdin.
Never put tokens in command-line arguments or configuration files.

New packages may initially be private. Make the release packages public in GitHub's
package settings and link them to the repository. Publish checks anonymous access
before making the release available. If that check fails, correct visibility and
retry the same Publish command. Customers do not need GitHub credentials.

See [Publish and remove releases](../release/publishing.md#maintainer-setup) for credential
requirements and the first-publication checklist. Release management uses the active
Docker CLI context, not a custom `dockerCommand` from the build configuration.

### Publish from a remote tag

1. Commit the application and Native changes you intend to release.
2. Create a release tag in the monorepo and push it to GitHub.
3. Preview Publish to check the resolved commits and destination.
4. Run Publish. It fetches those tags into fresh temporary checkouts, runs the tagged
   build tooling and its validation checks, then publishes the resulting artifacts.

```powershell
./build/release.ps1 Publish -Tag v0.1.0-preview.1 -Preview
./build/release.ps1 Publish -Tag v0.1.0-preview.1
```

To supply release notes, add `-Notes ./release-notes.md` after creating that file.
Releases are marked **prerelease** unless `-Stable` is supplied.

Publish never stashes, resets or checks out files in your working directories.
Uncommitted changes are excluded. Both annotated and lightweight tags are supported;
missing tags are errors. Publish never creates or moves a source tag, and rechecks
the remote source tags before making the release public.

Images are built locally in Docker, then promoted to GHCR. Installers contain
digest-pinned image references without bundled images. Development outputs in
`build/dist` stay untouched. Published copies are saved under `build/published/<tag>/`.
Assets at or above 2 GiB are rejected. Preview only resolves tags and reports the
planned operation; it does not build or require locally built images.

Use `-Config PATH` to select machine settings. The optional `nativeRemoteRepository`
field defaults to the application repository, using its `../../win-native` directory. Application source comes from
`-Repository`. `dockerCommand` must be `["docker"]`; select the required engine with
the active Docker context. Local `nativeRepository`, `nativeRevision`, image prefix
and bundling settings do not select release sources or outputs. Tags must contain
the updated build tooling with `--prepare-release` support.

### Release command options

| Argument / option | Applies to | Behavior |
| --- | --- | --- |
| `Publish`, `Preflight`, `Remove`, `Audit` | Required action | Publish a tagged release, check access without building, retire a release, or report release state. |
| `-Tag TAG` | Publish, Preflight, Remove | Required release tag; safe filename/tag characters, at most 64 characters. |
| `-Config PATH` | Publish | Optional JSON machine settings and `nativeRemoteRepository`. Prepared installer directories are not accepted. |
| `-Notes PATH` | Publish | UTF-8 release notes file. |
| `-Repository OWNER/REPO` | All | GitHub repository; defaults to `Context-B/RokoRAG`. Its owner determines the GHCR namespace. |
| `-Stable` | Publish | Publish as a stable release instead of a prerelease. |
| `-private` | Publish, Preflight | Allow private managed images, prompt for missing Docker login in a terminal, and keep the release as a draft. Does not change package visibility. |
| `-resume` | Publish | Reuse a retained completed build after checking its source tags and checksums against the release journal. |
| `-Preview` | Publish, Remove | Show the proposed operation without performing publication or removal. Audit is already read-only. |

The optional GitHub Actions **Build release artifacts** workflow produces Actions
downloads. It does not automatically publish a GitHub Release. The local Publish
command builds independently from the remote release tag.

### Remove and audit

```powershell
./build/release.ps1 Remove -Tag v0.1.0-preview.1 -Preview
./build/release.ps1 Remove -Tag v0.1.0-preview.1
./build/release.ps1 Audit
```

Remove checks all retained release manifests, including drafts, before deleting the
release and its exclusively referenced GHCR image versions. It keeps shared images,
upstream images and the Git tag. Missing or invalid manifests block cleanup.

**Removing a release can prevent previously downloaded installers from fetching its
images again.** Running installations and their local image caches are unaffected.
Use Remove instead of deleting individual attachments in the GitHub UI.

Audit reports missing or changed assets, drafts and incomplete operations. It does
not delete anything. Use it after an interrupted operation or a manual change on
GitHub.

### Retries and recovery

Successful publication copies its artifacts out and removes the temporary workspace.
A failed workspace is retained and its location printed. Retry Publish with the
same tag: it builds in a fresh workspace from the same journaled remote tags.
Moved tags are rejected; changed source requires new tags. A matching already
published release is reported as complete without rebuilding. Retry Remove with
the same tag even if the release has already disappeared:
its journal retains the dependencies needed to finish cleanup.

Publish and Remove share a remote lock. Their recovery journal lives on the
`rokorag-release-management` branch; preserve this branch. An abruptly terminated
process can leave `rokorag-release-lock` behind. Confirm that no maintainer still
has an operation running before following the
[lock recovery instructions](../release/publishing.md#lock-recovery).

For package deletion restrictions, abandoned drafts and first-time validation in a
disposable repository, see the [release operations guide](../release/publishing.md).

## Local database address

The local Python database fallback is port 5433; Docker development uses its
configured published port (normally 15432). Set the database URL explicitly when
running outside Docker rather than inferring it from container ports.
