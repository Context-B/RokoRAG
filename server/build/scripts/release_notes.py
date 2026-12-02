"""Installation guidance used when maintainers do not supply release notes."""

MARKER = '<!-- rokorag-generated-installation-notes -->'


def release_notes(args):
    if args.notes:
        return args.notes.read_text(encoding='utf-8')
    tag = args.tag
    native = f'rokorag-native-{tag}-win-x64.zip'
    docker = f'rokorag-docker-{tag}-linux-amd64.tar'
    docs = f'https://github.com/{args.repository}/blob/{tag}/docs/install/install.md'
    status = ('**Private testing draft.** The build and upload process verifies the artifacts; '
              'this is not a public release or a claim of completed installation testing. '
              'Container images may still be private. The Linux Docker host needs its own '
              'GHCR login with package read access; the publisher\'s login is not transferred.'
              if getattr(args, 'private', False) else
              'Matching Windows and Linux installation bundles. Internet access is required '
              'to download container images and installation prerequisites.')
    return f'''{MARKER}
# RokoRAG {tag}

{status}

## Choose your downloads

A complete installation uses **both bundles from the same release**: Native on Windows x64 and the server on a separate Linux x86-64 machine.

| Asset | What it is for |
| --- | --- |
| `{native}` | Windows Native agent and setup scripts. Download to the Windows machine. |
| `{docker}` | Linux server setup scripts and deployment files. Download to the Linux host. Container images are fetched separately from GHCR and upstream registries, not included in this TAR. |
| Files ending in `.sha256` | Checksums to verify the matching ZIP or TAR download. |
| `release-artifacts.json` | Release inventory, image references and checksums for support. You do not run this file. |
| **Source code (zip)** / **Source code (tar.gz)** | GitHub-generated source snapshots for developers, not installation bundles. |

## Install

1. Download both installation bundles and their matching `.sha256` files. Verify each archive before extracting it.
2. **Windows first:** extract `{native}`. Open PowerShell **as Administrator** in the extracted folder and run `./setup.ps1`. Follow the service-account and pairing prompts; keep the pairing code for Linux setup. Windows does not need Docker or a .NET SDK.
3. **Linux:** use a separate x86-64 Ubuntu, Debian, Fedora or Rocky Linux host with systemd. From the download directory:

```bash
sha256sum -c {docker}.sha256
mkdir -p rokorag-install
tar -xf {docker} -C rokorag-install
cd rokorag-install
sudo bash ./setup.sh
```

Use an empty extraction directory. Setup prepares Docker and Python prerequisites and requests the Windows pairing details. The Linux host must reach the Windows host and image registries. For private testing, authenticate GHCR for the account running Docker (setup runs as root), using a classic GitHub PAT with package read access. WSL one-machine installation and macOS are not supported by this release workflow.

On Windows, run `Get-FileHash ./{native} -Algorithm SHA256` and compare the result with the value in `{native}.sha256` before extracting.

See the [full setup and pairing instructions]({docs}) for host requirements, firewall ports and reruns.

## Releases versus Tags

**Releases** is the installation download page: built bundles plus GitHub's automatic source downloads. **Tags** identifies the source revision used to build a version; its ZIP and TAR.GZ downloads contain source code only. To install, choose the `rokorag-native-…zip` and `rokorag-docker-…tar` files under **Assets**.
'''
