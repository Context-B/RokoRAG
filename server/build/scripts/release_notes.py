"""Generate GitHub release guidance for the publisher.

release_notes reads an optional custom Markdown file. Otherwise it formats
the deployment choices without network access or changes to release assets.
"""

MARKER = '<!-- rokorag-generated-installation-notes -->'


def download_sections(native, docker, installer=None):
    """Return Markdown for two deployment paths using release asset filenames.

    Windows Setup is attached separately and has its own version sequence.
    Until its filename is known, describe the optional asset by pattern.
    """
    setup = installer or 'RokoRAG-Setup-<version>.exe'
    availability = '' if installer else ' Use this option only if the release includes the Setup EXE.'
    return f'''## Downloads

Choose **one** deployment below. Find the files under **Assets**. The **Source code** downloads are not installation bundles. You can skip `release-artifacts.json` unless you need the release inventory for support.

### WSLC + Win

**One Windows x64 PC.**{availability} Setup installs the Native Agent and the application using WSL Containers (WSLC). Skip the ZIP and TAR files.

- Download `{setup}` to install RokoRAG.
- Download `{setup}.sha256` to verify the installer.

In PowerShell, run `Get-FileHash .\\{setup} -Algorithm SHA256` using the downloaded filename. Compare the result with the checksum before running Setup. Windows may require a restart.

### Docker/Linux + Win

**Two machines.** Download **both archives from this release** and their checksums. Skip the Windows Setup EXE.

| Machine | Download | Checksum |
| --- | --- | --- |
| Windows x64 | `{native}` | `{native}.sha256` |
| Linux x86-64 | `{docker}` | `{docker}.sha256` |

Setup downloads container images separately from GHCR and upstream registries.'''


def release_notes(args):
    """Return Markdown for publisher arguments, preserving supplied notes verbatim."""
    if args.notes:
        return args.notes.read_text(encoding='utf-8')
    tag = args.tag
    heading = f'RokoRAG {tag}' if getattr(args, 'stable', False) else f'Engineering Preview\n\nRokoRAG {tag}'
    native = f'rokorag-native-{tag}-win-x64.zip'
    docker = f'rokorag-docker-{tag}-linux-amd64.tar'
    docs = f'https://github.com/{args.repository}/blob/{tag}/docs/install/install.md'
    status = ('**Private testing draft.** The build and upload process verifies the artifacts; '
              'this is not a public release or a claim of completed installation testing. '
              'Container images may still be private. The WSLC or Linux Docker host needs its own '
              'GHCR login with package read access; the publisher\'s login is not transferred.'
              if getattr(args, 'private', False) else
              'Internet access is required '
              'to download container images and installation prerequisites.')
    return f'''{MARKER}
# {heading}

{status}

{download_sections(native, docker)}

#### Install and pair the two machines

1. On Windows, run `Get-FileHash ./{native} -Algorithm SHA256` and compare the result with `{native}.sha256`.
2. **Windows first:** extract `{native}`. Open PowerShell **as Administrator** in the extracted folder and run `./setup.ps1`. Follow the service-account and pairing prompts; keep the pairing code for Linux setup. Windows does not need Docker or a .NET SDK.
3. **Linux:** use a separate x86-64 Ubuntu, Debian, Fedora or Rocky Linux host with systemd. From the download directory:

```bash
sha256sum -c {docker}.sha256
mkdir -p rokorag-install
tar -xf {docker} -C rokorag-install
cd rokorag-install
sudo bash ./setup.sh
```

Use an empty extraction directory. Setup prepares Docker and Python prerequisites and requests the Windows pairing details. The Linux host must reach the Windows host and image registries. For private testing, authenticate GHCR for the account running Docker (setup runs as root), using a classic GitHub PAT with package read access.

See the [full setup and pairing instructions]({docs}) for host requirements, firewall ports and reruns.

'''
