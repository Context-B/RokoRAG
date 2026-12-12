# Publish and remove releases

For the repository-root build commands, target outputs, and signing options, see [Build a release](../develop/developer-manual.md#build-a-release).

GitHub Releases holds the Windows ZIP, Linux deployment TAR, checksums and
`release-artifacts.json`. Public GHCR packages hold RokoRAG's images. Unmodified
third-party images remain at their pinned upstream locations. Customers do not
need GitHub credentials to install a published release.

Publish builds server/ and win-native/ from one remote tag in a fresh temporary
checkout of the monorepo. It runs the tagged application build tooling and validation checks,
then publishes installers with digest-pinned registry references and no embedded
images. Existing working directories and development builds stay unchanged.
Published copies are saved in `server/build/published/<tag>/`.

## Maintainer setup

Install GitHub CLI (`gh`), Docker CLI and the existing Python/uv build environment.
Authenticate `gh` to the release repository with permission to create releases,
write repository refs and contents, and read/write/delete the organization's
container packages. Local GHCR authentication uses a classic personal access token
with the applicable package scopes and organization authorization. Log Docker into
`ghcr.io` using password-stdin; never put credentials in build configuration or
command-line arguments. Customers need neither token.

The repository defaults to `Context-B/RokoRAG`; `-Repository owner/repo` selects a
disposable test repository or another distribution. Its owner determines the GHCR
namespace. Package names begin with `rokorag-`. The publishing account must have
administrator access to those packages for removal.

New GHCR packages may initially be private. In GitHub's package settings, make each
release package public. Publish verifies anonymous access and stops before making
the release available if a package is private. Change visibility and rerun Publish
with the same inputs. Link the packages to the repository in package settings.

## Publish

For the Windows installer guide, follow [Package and publish WSLC Help](../develop/developer-manual.md#package-and-publish-wslc-help). Publish the guide from the signed Setup EXE for that release.

Commit the intended application and Native source, create a monorepo tag, and push it.
From `server`:

```powershell
./build/release.ps1 Publish -Tag v0.1.0-preview.1 -Preview
./build/release.ps1 Publish -Tag v0.1.0-preview.1 -Notes ./release-notes.md
```

Prerelease is the default; use `-Stable` to publish a stable release. The tag must
already exist remotely. Lightweight and annotated tags are supported. Publish
never creates or moves source tags and never includes working-tree changes.

Release descriptions default to installation guidance: which assets to download,
Windows-first setup, Linux setup, checksums, private-testing requirements, and the
difference between source archives and installers. Supply `-Notes PATH` to replace
that description with your own release notes. Retries update empty or automatically
generated draft descriptions; manually edited descriptions are preserved unless
`-Notes` is explicitly supplied. GitHub's source ZIP/TAR.GZ links are automatic and
are not the installer downloads.

Preview resolves the remote tag and displays its commit and the planned
destinations. It does not build, push, or require locally prepared images.

Check authentication and existing package visibility without building:

```powershell
./build/release.ps1 Preflight -Tag v0.1.0-preview.2
```

To build and upload while packages are still private:

```powershell
./build/release.ps1 Preflight -Tag v0.1.0-preview.2 -private
./build/release.ps1 Publish -Tag v0.1.0-preview.2 -private
```

`-private` allows private managed GHCR packages and verifies uploaded images using
Docker's saved credentials. If those credentials are missing in an interactive
terminal, it prompts for your GitHub username and a hidden classic PAT, then logs
Docker in using password-stdin. Automated runs fail with login instructions instead
of prompting. Existing invalid credentials or insufficient permissions must be
corrected with `docker login ghcr.io`; the script does not repeatedly prompt.

The release remains a draft after successful upload and validation. Package
visibility is never changed by this flag, so already-public packages remain public.
Upstream images still require anonymous access. Test installations pulling private
images need their own Docker GHCR login and package read access. After making all
managed packages public, rerun Publish without `-private` to verify anonymous
access and publish the release. That final run currently rebuilds from the tag.

If an upload fails after the build completed, reuse the retained build:

```powershell
./build/release.ps1 Publish -Tag v0.1.0-preview.2 -private -resume
```

Resume uses only the workspace recorded in the release journal. It requires the
same remote tags and source commits, verifies both installer archives and their
embedded files, and compares archive checksums against the journal before uploading.
It does not accept an arbitrary directory. Keep the retained workspace and local
Docker images until publication succeeds. Missing or changed artifacts block resume.
Transient image upload failures make up to four attempts (three retries) with short backoff. GHCR's
bare "error from registry: denied" response gets one retry because identical pushes
have succeeded immediately afterward with unchanged credentials. Explicit authentication
and permission errors still fail immediately. A registry outage can require retrying later.

Publish runs these checks automatically before creating a build workspace. Preflight
reads the image catalog from the tagged commit, checks GitHub repository push access
and existing GHCR package visibility, and uses Docker's saved GHCR credentials to
start an empty upload for each managed image repository and attempt cancellation. GHCR currently returns HTTP 405 for cancellation; these empty sessions expire without publishing image data.
It uploads no image layers or manifests and creates no release. It also checks
anonymous access to upstream images. Docker credential helpers and DOCKER_CONFIG
are supported; credentials are never printed.

Without `-private`, existing private packages stop the operation before the build. New packages may
initially be private after their first real push, so their visibility still needs
to be set to public then. Preflight cannot guarantee later manifest publication or
GitHub writes against every organization rule; final upload and anonymous access
checks remain in place. Registry errors identify upload failures separately from
anonymous access failures and name the affected image.

Use `-Config PATH` for optional JSON configuration. `nativeRemoteRepository` defaults
to the application remote (`-Repository`), using its `../../win-native` directory. A different remote explicitly selects a separate Native repository, which requires the same tag.
`dockerCommand` must be `["docker"]`. Select a Linux Docker engine using the active
Docker context. Source paths, revisions, image prefix and bundling settings in a
local build configuration are not imported. The old `-Directory` option is removed.

Publish fetches tags into new temporary Git repositories and checks out the resolved
commits in detached HEAD mode. It neither stashes nor changes your checkouts. The
tagged build tooling runs with locked Python dependencies using uv. It must include
the updated `--prepare-release` support; older tags are rejected with instructions
to tag a commit containing that tooling. Native's tagged SDK and build requirements
must be installed on the Windows build machine.

Publish checks both installer checksums and their embedded file manifests and
matching source metadata. It checks the entire image catalog before uploading.
Images receive content-derived tags for reuse; installers and release manifests
depend on immutable registry digests. Docker uploads only missing layers.

A draft is created before image promotion. All installer assets, checksums and image
dependencies must verify before it becomes a published release. Assets at or above
2 GiB are rejected. A failed operation leaves a recoverable draft: rerun the same
command with the same tag. Both remote tag identities are journaled and checked
again before publication; moved tags cause failure. Different source requires a new tag.
Published releases cannot be overwritten through this tool.

Successful publication copies artifacts to `build/published/<tag>` and removes the
temporary workspace. Cleanup retries read-only Git files on Windows. If a file is
still locked, cleanup reports a warning with the remaining path; the completed
release is not reported as failed and does not need rebuilding or uploading again.
Publication failures retain the workspace and print its location. Retrying
without `-resume` builds in a fresh workspace from the same recorded tags. With
`-resume`, a completed build can be reused after journal and checksum verification.
Old failed workspaces can be removed manually once no operation
uses them. A matching published release returns successfully without rebuilding.
Docker's normal image/layer caches remain available between runs.

The existing optional Actions build workflow is under the repository-root
`../../.github/workflows/release.yml`. It builds downloadable Actions artifacts; it does
not publish a GitHub Release. Its Windows runner and registry
configuration remain required when using that optional workflow.

## Remove

```powershell
./build/release.ps1 Remove -Tag v0.1.0-preview.1 -Preview
./build/release.ps1 Remove -Tag v0.1.0-preview.1
./build/release.ps1 Audit
```

Remove retires the GitHub Release and then deletes only its RokoRAG GHCR image
versions that no remaining release or draft references. It preserves the Git tag,
upstream images, shared images and image versions carrying additional unknown tags.
An invalid or missing retained manifest blocks removal. Legacy releases require a
reviewed dependency manifest before automated cleanup can safely operate.

The tool promotes linux/amd64 images, including OCI indexes containing one runtime
image and its BuildKit provenance attestations. It verifies the uploaded index
digest against the tested local image identity and preserves the attestations.
Additional runtime platforms and unrelated artifacts are rejected. Removal supports
this same index layout and does not broadly prune untagged registry content.

Removing a release retires its online installation support: previously downloaded
installers may no longer be able to fetch images. Existing running containers and
local Docker caches are not removed.

Operations are journaled on the `rokorag-release-management` branch. If image
deletion fails after the release is removed, rerun Remove with the same tag. The
journal preserves its dependency manifest. GitHub can reject deletion of public
package versions with more than 5,000 downloads; that requires GitHub Support.

Use these commands instead of deleting individual attachments in the Releases UI.
Audit reports missing/changed assets, drafts, unfinished operations and published
releases removed outside the tool. It does not delete anything. An incomplete
managed draft can be abandoned with Remove. If a push was interrupted before its
digest was recorded, rerun Publish first to reconcile it before abandoning it.

## Lock recovery

Publish and Remove acquire the same atomic remote Git reference,
`refs/heads/rokorag-release-lock`. A second operation fails rather than racing it.
An abrupt process termination can leave that lock behind; no timeout automatically
steals it.

Inspect the lock and run Audit. Confirm with the other maintainers that no operation
is still running, then explicitly remove only this lock reference:

```powershell
gh api repos/Context-B/RokoRAG/git/ref/heads/rokorag-release-lock
gh api --method DELETE repos/Context-B/RokoRAG/git/refs/heads/rokorag-release-lock
```

Retry the interrupted operation. Do not delete the management branch: it contains
the recovery journals. Protect it against accidental deletion and keep normal
repository backups. Both branches contain metadata, not credentials.

Before the first customer publication, exercise Publish, anonymous installation,
two releases sharing images, and Remove in a disposable repository/package
namespace. Unit tests mock the GitHub APIs; they do not validate account permissions
or real registry visibility.
