#!/usr/bin/env bash
# Elevated helper, also used inside WSL. Never runs application deployment.
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'Run this helper via sudo.' >&2; exit 1; }
# Only the Windows WSL bootstrap supplies an account. Native Linux installation
# administers the system daemon as root and needs no interactive-user membership.
target_user=${1:-}
if [[ -n $target_user ]]; then
    [[ $target_user != root ]] && id "$target_user" >/dev/null
fi
source "$(dirname -- "${BASH_SOURCE[0]}")/unix-common.sh"
linux_platform
[[ $(uname -m) == x86_64 ]] || { echo 'The current RokoRAG launcher requires an x86_64 Docker host.' >&2; exit 1; }
if [[ $(< /proc/1/comm) != systemd ]]; then
    echo 'systemd is required. In WSL, enable [boot] systemd=true in /etc/wsl.conf, terminate this distribution from Windows, then rerun.' >&2
    exit 20
fi
# Respect an existing Docker installation. Do not replace Podman or distro packages.
if ! command -v docker >/dev/null; then
    if [[ $package_manager == dnf ]]; then
        dnf install -y ca-certificates
        # Rocky minimal hosts may already provide curl through curl-minimal.
        command -v curl >/dev/null || dnf install -y curl
        curl --fail --show-error --silent --location --proto '=https' "https://download.docker.com/linux/$docker_repository/docker-ce.repo" -o /etc/yum.repos.d/docker-ce.repo
        dnf install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
    else
        apt-get update
        apt-get install -y ca-certificates curl
        install -m 0755 -d /etc/apt/keyrings
        curl --fail --show-error --silent --location --proto '=https' "https://download.docker.com/linux/$docker_repository/gpg" -o /etc/apt/keyrings/docker.asc
        chmod a+r /etc/apt/keyrings/docker.asc
        cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/$docker_repository
Suites: ${VERSION_CODENAME:?Missing distribution codename}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
        apt-get update
        apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
    fi
fi
echo 'Checking Docker Compose...'
docker compose version
run_with_progress() {
    local label=$1 limit=$2
    shift 2
    echo "$label (timeout: ${limit}s)..."
    timeout "$limit" "$@" &
    local command_pid=$! elapsed=0 result=0
    while kill -0 "$command_pid" 2>/dev/null; do
        sleep 2
        elapsed=$((elapsed + 2))
        if (( elapsed % 10 == 0 )); then
            echo "$label: still waiting (${elapsed}s elapsed)."
        fi
    done
    wait "$command_pid" || result=$?
    if (( result != 0 )); then
        echo "$label failed (exit $result; 124 means timed out)." >&2
        echo 'Inside the Linux distribution, inspect: sudo systemctl status docker --no-pager' >&2
        echo 'Then: sudo journalctl -u docker -n 50 --no-pager' >&2
        return "$result"
    fi
    echo "$label: complete."
}
run_with_progress 'Starting Docker service' 120 systemctl enable --now docker
run_with_progress 'Checking Docker engine response' 30 docker --host unix:///var/run/docker.sock info --format '{{.ServerVersion}}'
if [[ -n $target_user ]] && ! id -nG "$target_user" | tr ' ' '\n' | grep -qx docker; then
    echo "Adding $target_user to docker (grants root-equivalent Docker access)."
    usermod -aG docker "$target_user"
    echo 'WSL account group membership updated; Windows setup will continue with a new WSL command.'
    exit 20
fi
echo 'Docker prerequisites ready.'
