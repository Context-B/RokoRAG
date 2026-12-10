#!/usr/bin/env bash
# Shared by the release installer and the standalone WSL engine bootstrap.
linux_platform() {
    source /etc/os-release
    case "$ID" in
        debian|ubuntu) platform=debian; package_manager=apt-get; docker_repository=$ID ;;
        fedora) platform=fedora; package_manager=dnf; docker_repository=fedora ;;
        rocky) platform=rocky; package_manager=dnf; docker_repository=rhel ;;
        *) echo "Unsupported distribution: $ID" >&2; return 1 ;;
    esac
}

setup_main() {
    local platform=$1
    local package_manager docker_repository
    shift
    local original_arguments=("$@")
    local setup_dir root prerequisites_only=false context=default image_repository_prefix=''
    setup_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
    root=$(cd "$setup_dir/../.." && pwd)
    while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h)
            echo 'Usage: bash setup.sh [--prerequisites-only] [--image-repository-prefix HOST/NAMESPACE] [-- deploy.py install options]'
            echo 'Default: --layout two-machine --role docker. Linux setup elevates once with sudo; macOS runs as the login user.'
            return 0 ;;
        --prerequisites-only) prerequisites_only=true; shift ;;
        --image-repository-prefix)
            [[ $# -ge 2 && -n $2 && $2 != --* ]] || { echo 'Supply --image-repository-prefix HOST/NAMESPACE.' >&2; return 1; }
            image_repository_prefix=$2; shift 2 ;;
        --image-repository-prefix=*) image_repository_prefix=${1#*=}; shift
            [[ -n $image_repository_prefix ]] || { echo 'Image repository prefix cannot be empty.' >&2; return 1; } ;;
        *) break ;;
    esac
    done
    if [[ ${1:-} == -- ]]; then shift; fi
    local argument
    for argument in "$@"; do
        case "$argument" in
            --layout|--layout=*|--role|--role=*|--config|--config=*)
                echo 'This entry point installs the two-machine Docker role. Setup reports the settings path; do not override --config.' >&2
                return 1 ;;
        esac
    done
    if [[ -n $image_repository_prefix ]]; then export ROKORAG_IMAGE_REPOSITORY="$image_repository_prefix"; fi
    if [[ $platform == mac ]]; then
        echo 'Protocol 2 currently supports a Linux Docker host. macOS evaluation support is deferred.' >&2
        return 1
        [[ $EUID != 0 ]] || { echo 'Run macOS setup as your login user, not root or sudo bash.' >&2; return 1; }
        [[ $(uname -s) == Darwin ]] || { echo 'This entry point requires macOS.' >&2; return 1; }
    else
        [[ $(uname -s) == Linux ]] || { echo 'This entry point requires Linux.' >&2; return 1; }
        linux_platform || return 1
        [[ $(uname -m) == x86_64 ]] || { echo 'This release requires an x86_64 Docker host.' >&2; return 1; }
    fi
    if [[ $platform != mac && $EUID != 0 ]]; then
        echo 'Linux installation requires administrator access. Continuing with sudo.'
        echo 'Docker runs as a system service; no login account is added to the docker group.'
        sudo --preserve-env=ROKORAG_IMAGE_REPOSITORY,ROKORAG_DOCKERHUB_REGISTRY,ROKORAG_GHCR_REGISTRY,ROKORAG_QUAY_REGISTRY -H bash "$setup_dir/unix-common.sh" "${original_arguments[@]}"
        return $?
    fi
    # Fail before changing the system when a source checkout lacks release artifacts.
    if ! $prerequisites_only; then
        [[ ( -f "$root/release-manifest.json" || -f "$root/deployment/swarm/bin/linux-amd64/manifest.json" ) && -f "$root/deployment/swarm/bin/linux-amd64/secret-entrypoint" ]] || {
            echo 'Use a complete release bundle with its compiled launcher, or --prerequisites-only.' >&2; return 1;
        }
        source "$setup_dir/disk-space.sh"
        check_install_space "$root"
    fi
    if [[ $platform == mac ]]; then
        if ! command -v brew >/dev/null; then
            local brew_installer
            brew_installer=$(mktemp)
            curl -fsSL --proto '=https' https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh -o "$brew_installer"
            /bin/bash "$brew_installer"
            rm -f "$brew_installer"
            if [[ -x /opt/homebrew/bin/brew ]]; then eval "$(/opt/homebrew/bin/brew shellenv)"; else eval "$(/usr/local/bin/brew shellenv)"; fi
        fi
        local formula
        for formula in uv colima docker docker-compose; do
            brew list --versions "$formula" >/dev/null || brew install "$formula"
        done
        mkdir -p "$HOME/.docker/cli-plugins"
        local plugin
        for plugin in compose; do
            if [[ ! -e "$HOME/.docker/cli-plugins/docker-$plugin" ]]; then
                ln -s "$(brew --prefix)/lib/docker/cli-plugins/docker-$plugin" "$HOME/.docker/cli-plugins/docker-$plugin"
            fi
        done
        # A separate profile avoids modifying any existing Colima VM.
        context=colima-rokorag
        if ! docker --context "$context" info >/dev/null 2>&1; then
            if [[ $(uname -m) == arm64 ]]; then
                brew list --versions qemu >/dev/null || brew install qemu
                colima start rokorag --arch x86_64 --vm-type qemu --cpu 4 --memory 8
            else
                colima start rokorag --cpu 4 --memory 8
            fi
        fi
    else
        # Explicit local socket: an inherited remote Docker context must not mask readiness.
        unset DOCKER_CONTEXT DOCKER_HOST DOCKER_TLS_VERIFY DOCKER_CERT_PATH DOCKER_CONFIG
        bash "$setup_dir/linux-engine.sh"
        if ! $prerequisites_only; then
            check_install_space "$root" "$(docker --host unix:///var/run/docker.sock info --format '{{.DockerRootDir}}')"
        fi
        if ! command -v curl >/dev/null; then
            "$package_manager" install -y curl ca-certificates
        fi
        export PATH="$HOME/.local/bin:$PATH"
        if ! command -v uv >/dev/null; then
            local uv_installer
            uv_installer=$(mktemp)
            curl -fsSL --proto '=https' https://astral.sh/uv/install.sh -o "$uv_installer"
            sh "$uv_installer"
            rm -f "$uv_installer"
        fi
    fi
    unset DOCKER_HOST DOCKER_TLS_VERIFY DOCKER_CERT_PATH
    export DOCKER_CONTEXT=$context
    docker --context "$context" compose version
    local engine
    engine=$(docker --context "$context" info --format '{{.OSType}}/{{.Architecture}}')
    [[ $engine == linux/x86_64 || $engine == linux/amd64 ]] || { echo "Unsupported engine: $engine; linux/amd64 required." >&2; return 1; }
    uv python install 3.13
    if $prerequisites_only; then echo 'Prerequisites ready.'; return 0; fi
    cd "$root"
    uv sync --frozen --python 3.13 --group backup-host
    .venv/bin/python -c 'from pathlib import Path; from scripts.deployment.launcher_artifact import load_launcher; load_launcher(Path.cwd())'
    # Use an explicit setup-owned config; never silently retarget an existing deployment.
    local config="$root/.local/setup/$platform.json"
    if [[ -f "$root/.release-bundle" ]]; then
        config=$(.venv/bin/python -c 'from scripts.deployment.installation_paths import settings_path; from pathlib import Path; print(settings_path(Path.cwd()))')
        local state_dir
        state_dir=$(dirname "$config")
        if [[ $platform != mac ]]; then
            [[ ! -L "$state_dir" ]] || { echo "Installation state directory must not be a symbolic link: $state_dir" >&2; return 1; }
            mkdir -p "$state_dir"
            chown root:root "$state_dir"
            chmod 700 "$state_dir"
        elif [[ ! -d "$state_dir" ]]; then
            # Colima belongs to the macOS login account.
            sudo mkdir -p "$state_dir"
            sudo chown "$(id -u):$(id -g)" "$state_dir"
            sudo chmod 700 "$state_dir"
        fi
        [[ -w "$state_dir" ]] || { echo "Installation state is owned by another account: $state_dir" >&2; return 1; }
        umask 077
        local previous=()
        if [[ -f "$root/.local/setup/$platform.json" ]]; then
            previous=(--previous-config "$root/.local/setup/$platform.json")
        fi
        .venv/bin/python -m scripts.setup.install_state "$config" "$context" --source "$root" "${previous[@]}"
    else
        .venv/bin/python scripts/setup/target_config.py "$config" "$context"
    fi
    echo "Deployment settings: $config"
    # Hostname and HTTPS credentials are collected together by deploy setup,
    # before it publishes any application interfaces.
    if [[ -n $image_repository_prefix ]]; then
        .venv/bin/python -m scripts.setup.image_repository "$config" "$image_repository_prefix"
    fi
    # Install maintenance before deployment so an interrupted install is resumable.
    # Its runtime contains code and dependencies, never the bundled Docker image tar.
    local maintenance_root
    maintenance_root=$(.venv/bin/python -m scripts.setup.maintenance_runtime "$root") || return $?
    # systemd must be able to execute both the venv and its base interpreter.
    # uv's root-user default puts the latter under /root, even for a venv in /opt.
    export UV_PYTHON_INSTALL_DIR=/opt/rokorag/python
    uv python install 3.13 || return $?
    local service_python
    service_python=$(uv python find --managed-python --system --no-project 3.13) || return $?
    (cd "$maintenance_root" && UV_PROJECT_ENVIRONMENT=.venv uv sync --frozen --python "$service_python" --group backup-host) || return $?
    if command -v restorecon >/dev/null; then
        restorecon -RF "$UV_PYTHON_INSTALL_DIR" "$maintenance_root" || return $?
    fi
    # Exercise systemd's execution context before provisioning any database keys.
    systemd-run --quiet --wait --pipe --collect --property=NoNewPrivileges=yes \
        --working-directory="$maintenance_root" "$maintenance_root/.venv/bin/python" \
        -c 'import scripts.deployment.tde' || {
            echo "systemd could not run the installed Python and TDE dependencies in $maintenance_root. Inspect the service error above." >&2
            return 1
        }
    .venv/bin/python -m scripts.setup.lifecycle_launchers /opt/rokorag --runtime "$maintenance_root" || return $?
    echo 'Installed lifecycle commands: /opt/rokorag/{start,stop,restart,reset,restore}.sh'
    "$maintenance_root/.venv/bin/python" scripts/deploy.py install --layout two-machine --role docker --config "$config" "$@" || return $?
    (cd "$maintenance_root" && .venv/bin/python -c 'from scripts.deployment.export_service import install; import sys; install(sys.argv[1])' "$config") || return $?
    (cd "$maintenance_root" && .venv/bin/python -c 'from deployment.swarm.native_credentials import install_timer; import sys; install_timer(sys.argv[1])' "$config") || return $?
    .venv/bin/python -m scripts.setup.verify_console "$config" || return $?
    echo 'RokoRAG Linux setup complete. Native access, application services, Native certificate renewal timer, and Console URL verified.'
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    set -euo pipefail
    if [[ $(uname -s) == Darwin ]]; then setup_main mac "$@"; else setup_main linux "$@"; fi
fi
