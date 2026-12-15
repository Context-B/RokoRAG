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

### Configure the cache and writable registry before the first build

Follow [Configure image sources before building RokoRAG](image-registries.md) to provision the writable registry on Proxmox, verify the Docker Hub cache, set the PowerShell or Bash source variables, and test a push and a digest-qualified pull from the target. Working-tree builds require the writable repository override.

### Build a release

From the repository root in PowerShell 7.4 or later, run `.\build.ps1` for the target menu. Append `-Plan` to any target to preview its build. Files appear under `server/build/dist/`.

A real build removes previous artifacts for all selected outputs before checking prerequisites or packaging. After a failed build, rerun it successfully before looking for an installer or archive in those folders. Previewing a build preserves existing outputs.

| Command | Files to distribute |
| --- | --- |
| `.\build.ps1 docker-win` | The server TAR in `docker/` and Windows Native ZIP in `native/`, each with its SHA-256 sidecar |
| `.\build.ps1 wslc-win` | `wslc/RokoRAG-Setup-<installer-version>.exe` |
| `.\build.ps1 native` | The Windows Native ZIP and checksum in `native/` |
| `.\build.ps1 docker-server` | The server TAR and checksum in `docker/` |
| `.\build.ps1 all` | Both full distributions using the same compiled and signed Native files |

The Docker TAR and Windows EXE contain release metadata and deployment code. Setup pulls container images by digest. All targets share the same image source rules.

**Which source and version will ship?** The default includes Git-visible working files. For a signed customer build from committed source, for example, run `.\build.ps1 all -Committed -Version rc-001` with a fresh release label. The label identifies the archives and image tags. Windows Setup reserves its numeric installer version separately. Use `-Config` for the release build JSON and `-InstallerConfig` for the Windows installer JSON. Set up the [installer inputs](../../server/deployment/windows-installer/README.md) and [Native signing credentials](../../server/build/README.md#sign-a-native-release) before a signed build.

**What if signing fails?** The build reports the failed step and exits. For a customer release, correct the signing problem and rerun. For a development VM, the error includes a retry command such as `.\build.ps1 wslc-win -no-sign`. Distribute `RokoRAG-Setup-<installer-version>-unsigned-test.exe` for that test.

From `server/build/dist`, use `..\..\..\build.ps1 docker-win` to invoke the root script.

#### Configure the Windows installer for `wslc-win`

Only the `wslc-win` build produces the Windows Setup EXE and reads `windows-installer.local.json`. The `all` target includes this build. You can skip this section for `docker-win`, `docker-server` and `native`.

Run these commands from the repository root. All filenames in the table are relative to `server/build/`.

| Command | Installer configuration | Release configuration |
| --- | --- | --- |
| `.\build.ps1 docker-win` | None. This target produces archives and skips Setup. | `build.local.json` if present, otherwise `build.json` |
| `.\build.ps1 wslc-win` or `.\build.ps1 all` | `windows-installer.local.json` | `ReleaseBuildConfig` from the installer JSON, otherwise `windows-release.json` |

For a first Setup build, copy the [example configuration](../../server/build/windows-installer.example.json) to **`server/build/windows-installer.local.json`**. Keep an existing local copy. Git ignores this file. To keep it elsewhere, run `.\build.ps1 wslc-win -InstallerConfig C:\RokoRAG\config\windows-installer.local.json`. Use `-Config` to override the release configuration independently.

The following example includes optional settings for local upgrade testing and repackaging. Replace the tool paths and checksum for your machine. Relative paths inside the JSON resolve from the directory containing the JSON file. Use doubled backslashes in JSON strings for Windows paths.

```json
{
  "ReleaseBuildConfig": "windows-release.json",
  "PythonRuntimeZip": "C:\\RokoRAG\\tools\\python-3.13.17-embed-amd64.zip",
  "PythonRuntimeSha256": "REPLACE_WITH_THE_PUBLISHED_SHA256",
  "Version": "0.2.24",
  "Wix": "C:\\RokoRAG\\tools\\wix-6.0.2\\wix.exe",
  "UpgradeInstalledRelease": true,
  "NativeRelease": "C:\\RokoRAG\\releases\\rc-001\\native",
  "ApplicationRelease": "C:\\RokoRAG\\releases\\rc-001\\application"
}
```

| Setting | When needed | Purpose |
| --- | --- | --- |
| `ReleaseBuildConfig` | Optional | Selects the configuration for building Native and the application. Omit it to use the repository's `server/build/windows-release.json`, including when the installer JSON lives elsewhere. |
| `PythonRuntimeZip` | Required | Windows x64 embeddable Python 3.13 ZIP bundled with Setup so the deployment helper can run without a separate Python installation. |
| `PythonRuntimeSha256` | Required | Published 64-character SHA-256 checksum for that exact ZIP. The build stops if the archive differs. Update both Python settings together. |
| `Version` | Required | Minimum numeric installer version. Each build reserves an unused version for Setup and both MSIs. Failed builds consume their numbers too. |
| `Wix` | Required | Path to the WiX 6.0.2 executable that compiles the MSIs and Setup EXE. See [build prerequisites](../../server/deployment/windows-installer/README.md#build-inputs) for the required extensions. |
| `UpgradeInstalledRelease` | Optional | Set to `true` to verify the active installation on the build PC, if present, and target it for upgrade with a higher version. Omit or set to `false` to skip detection. For an explicit upgrade source, supply `UpgradeFrom` and `UpgradeFromManifest` together with detection disabled. |
| `NativeRelease` | Prepared releases only | Directory containing the extracted Windows Native ZIP, including `release-manifest.json`. |
| `ApplicationRelease` | Prepared releases only | Directory containing the extracted Linux x64 server TAR, including `release-manifest.json` and the registry image references. |

**Rebuild Setup from existing releases.** For normal builds, omit both release directories. The root script extracts fresh archives into temporary directories, writes their paths to a temporary `prepared.json` and removes the staging files after the build. Your local JSON stays unchanged.

To iterate on the installer without rebuilding Native or the images, retain the matching signed Native ZIP and server TAR from a coordinated build such as `.\build.ps1 all`. Extract each archive into its own directory and set the two paths above to the directories containing the manifests. Then run the installer script directly from the repository root.

```powershell
.\server\build\build-windows-installer.ps1 -UsePreparedRelease
```

This produces a new `server/build/dist/RokoRAG-Setup-<installer-version>.exe`. The direct script writes to `dist/`, while the root build places Setup in `dist/wslc/`.

### Package and publish WSLC Help

The WSLC release download is the signed Setup EXE. Build from the intended local release snapshot. The default build embeds the full guide. Use the second command when you want every Help link to open a local **No help** page.

```powershell
.\build.ps1 wslc-win -Committed -Version rc-001
.\build.ps1 wslc-win -Committed -Version rc-001 -ExcludeHelp
```

Choose one command per build. Add `-Plan` to preview the embedded Help mode. For the full guide, provision Python and the pinned Markdown 3.8.2 renderer in the build host’s uv cache beforehand (for example, run `uv run --script server/scripts/deployment/wslc_help.py --help` during tool provisioning). Help generation runs with uv offline. The placeholder uses Python’s standard library and skips guide rendering and source staging. Both modes build independently of Pages and GitHub release publication. With the `all` target, the option applies to WSLC Help.

Edit [the WSLC guide source](../wslc/guide.md) and its referenced procedures. Preserve topic IDs and section anchors. Full builds validate required topics, links and illustrations. Setup and Control read the embedded directory from disk. The Console serves it at `/static/wslc-help/`. Setup assigns its numeric version independently of the release label.

**Publish the initial hosted guide.** Configure GitHub Pages to deploy via GitHub Actions and reserve the `gh-pages` branch for site history. From the default branch, dispatch the **Publish Windows Help** workflow after uploading the signed Setup EXE. Use the installer version displayed by Setup and record the digest from the release build host.

```powershell
$version = '0.2.90'
$tag = 'v0.2.90-preview.1'
$exe = Get-Item "server/build/dist/wslc/RokoRAG-Setup-$version.exe"
$sha = (Get-FileHash -LiteralPath $exe.FullName -Algorithm SHA256).Hash
gh release upload $tag $exe.FullName
gh workflow run windows-help.yml -f mode=initial -f version=$version -f release_tag=$tag -f sha256=$sha
gh run list --workflow windows-help.yml --limit 3
```

The workflow verifies the checksum, signature and embedded version. WiX extracts the application MSI and its Help files without running Setup. A placeholder installer is ineligible for publication. Retry a failed publication using the same initial inputs and digest.

**Correct or restore a hosted edition.** For a correction, base the documentation edits on the source for that installer version, review them, and push the reviewed commit. For a restore, select a commit from the published `gh-pages` history that contains the desired edition. Supply a full commit SHA in either command.

```powershell
gh workflow run windows-help.yml -f mode=correction -f version=$version -f revision=$reviewedDocsCommit
gh workflow run windows-help.yml -f mode=restore -f version=$version -f revision=$previousPagesCommit
```

Validate the affected topic and an adjacent release after publication. On a fresh installation, open Dashboard → Help and check **Hosted guide**, then block Pages and reopen the same section to check **Packaged guide**. Stop WSL and open Control → Help → **Recover administrator sign-in**. For an excluded build, check general Help, sign-in recovery and a contextual link for **No help**. Before preview sign-off, have a second maintainer rehearse publication, correction and restore on a test release and record the workflow runs.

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
Copy-Item ./server/build/build.json ./server/build/build.local.json
```

Edit the local copy; it is ignored by Git. The launcher prefers `build.local.json`
when present, otherwise `build.json`. `-config PATH` selects another configuration.

| Setting | Purpose / default |
| --- | --- |
| `nativeRepository` | Native source checkout; relative to the configuration file. |
| `nativeRevision` | Native revision for committed builds; defaults to `HEAD`. |
| `imageRepositoryPrefix` | Registry and namespace, such as `ghcr.io/context-b`. This is the canonical production prefix. Development overrides the publish destination and pull prefix with `ROKORAG_IMAGE_REPOSITORY`. |
| `dockerCommand` | Docker command argument array; defaults to `["docker"]`, using the active Docker context. |

Do not store registry credentials in this file. Authenticate the Docker client to
an external registry before building. See the [build reference](../../server/build/README.md)
for Docker context and WSL configurations.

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
