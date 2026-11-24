# Platform setup

Use an extracted, matching release bundle on the Windows Native host and Linux
Docker host. Setup consumes compiled application artifacts; compilation belongs
to the build pipeline. See [Getting started](install.md).

## Windows Native

Run `./setup.ps1` in an elevated PowerShell session. The default is Native only.
One-machine/WSL and Windows-hosted Docker setup are currently rejected before
prerequisite changes. The Windows machine does not need Python, uv, Docker, Go,
or the .NET SDK. Setup checks the Native runtime requirements.

Setup installs Native under `%ProgramFiles%\RokoRAG\Native` and starts
`RokoRAGNativeAgent` as an automatic service. It asks for an ordinary local or domain
service account and captures the password using the Windows credential prompt.
The password is passed in memory to Windows service/task APIs, not recorded in
RokoRAG configuration or command arguments. Managed service accounts are not yet
supported. If the account password changes, rerun elevated setup with that account
to update the stored Windows service credentials; Windows does not synchronize them.

Setup offers managed firewall rules on all network profiles or externally managed rules for
TCP 7444 and 7446. It does not require a fixed Docker-host IP. Port 7443 is local
management only. An existing incompatible Native process must be stopped before
setup can start the selected release.

From elevated PowerShell create a code using
`./scripts/create-pairing-code.ps1 -agentendpoint https://windows-host:7446`.
The admin pipe authorizes code creation locally; Linux enrollment uses HTTPS.

## Linux Docker host

Ubuntu/Debian and Fedora have bootstrap scripts. Run `sudo ./setup.sh` from the
bundle root (or `sudo bash scripts/setup/debian.sh` / `fedora.sh`). Setup requires
an x86_64 Linux host with systemd and a local Docker Engine Unix socket. A remote
Docker context is not supported by the host maintenance model.

Setup checks/installs Docker Engine and Compose, enables the daemon, and checks
it responds. It installs uv and Python 3.13 and the locked deployment dependencies.
Buildx, Go and .NET SDK are not deployment prerequisites. Docker remains a root-owned
system service: no user-group change or logout is necessary. Linux VMs running
ordinary Docker Engine do not need nested virtualization.

The host must reach Windows TCP 7444/7446 and any registries needed by the bundle.
Locally built images can be included in the ZIP; third-party images still come
from their configured registries. To override an image repository, use
`sudo ./setup.sh --image-repository-prefix registry.example.com:5001/rokorag`.
The target Docker daemon must trust that registry's TLS certificate.

Allow disk space for both installation media and unpacked container layers/model
caches. Check `df -h / /var/lib/docker /var/lib/containerd` and, on LVM installations,
`sudo vgs`; a large VHDX does not imply a large root filesystem. Do not delete data
volumes to solve certificate or pairing failures.

Persistent settings/state/identity: `/var/lib/rokorag/installations/<stack>`.
Maintenance runtime: `/opt/rokorag/runtime-<content-hash>`.
Setup registers `rokorag-maintain-<stack>.timer` after successful deployment. It
runs at boot and hourly as root. It renews certificates using the same private keys
and updates only credential-consuming services. Check:

```bash
sudo systemctl status rokorag-maintain-rokorag.timer --no-pager
sudo journalctl -u rokorag-maintain-rokorag.service --no-pager -n 50
```

See [Native pairing](../operate/native-pairing.md) for recovery and explicit replacement.

## Deferred platforms

WSL one-machine evaluation and macOS bootstrap are deferred for protocol 3.
Existing WSL helper code is not a supported route around this restriction. There
is no automatic migration or parallel SPIRE trust flow.
# One invocation per machine

On Windows, run the release bundle's `setup.ps1` as Administrator. Setup checks
free space, installs Native at its stable Program Files path, configures the
runtime account and firewall, provisions machine identity before the first
service start, and verifies management, gRPC, and enrollment listeners. Existing
identity is retained. Setup offers to generate the pairing code immediately;
confirm an endpoint reachable from Linux. No manual identity-initialization
command or second Native launch is required. Ambiguous or damaged identity state
requires an explicit recovery decision rather than silently discarding trust.

On Linux, run `sudo ./setup.sh` from the extracted release. Setup prepares Docker
and Python, collects browser-facing addresses, and requests the pairing code
before importing application images. Saved pairing and settings are reused on
reruns. It installs maintenance and lifecycle commands and checks the configured
Console URL (including redirects) before reporting setup complete. That URL must
resolve from both the Docker host and the administrator's browser. A browser
login remains necessary to validate the administrator's actual session.

Disk preflight reports capacity and free space per filesystem. Linux uses a
conservative image-storage budget of at least 64 GiB, increasing to 32 GiB plus
twice the bundled image archive size if larger, with 4 GiB runtime headroom.
Existing Docker/containerd storage counts toward that budget; reruns retain an
8 GiB free image-workspace floor. Separately mounted Docker/containerd stores are
checked individually. This is a planning estimate, not a measured compressed-to-
expanded image guarantee. Indexed data, additional models and backups require
extra capacity. Windows computes its additional requirement from the actual
release files and Native staging plus state/runtime headroom. Extracted bundles
and downloaded ZIPs already consume disk space before setup starts.
