#!/usr/bin/env bash
# Check privileged Linux setup orchestration with mocked engine and deployment
# commands.
# Root-only mocked Linux orchestration: no actual package/service/Docker changes.
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'Run this mocked test as root.' >&2; exit 1; }
root=$(cd "$(dirname "$0")/.." && pwd)
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
export SETUP_TEST_LOG="$fixture/commands"

# Real engine helper, mocked privileged commands. Native Linux must not touch groups.
docker() {
    printf 'docker %s\n' "$*" >> "$SETUP_TEST_LOG"
    if [[ $1 == info ]]; then echo 29.1.3; fi
}
systemctl() { printf 'systemctl %s\n' "$*" >> "$SETUP_TEST_LOG"; }
timeout() { shift; "$@"; }
ps() { echo systemd; }
id() {
    if [[ ${1:-} == -nG ]]; then echo users; else return 0; fi
}
usermod() { printf 'usermod %s\n' "$*" >> "$SETUP_TEST_LOG"; }
( source "$root/scripts/setup/linux-engine.sh" )
! grep -q usermod "$SETUP_TEST_LOG"
grep -q 'systemctl enable --now docker' "$SETUP_TEST_LOG"
# WSL's explicitly supplied account still uses the existing group path.
set +e
( set -- wsl-user; source "$root/scripts/setup/linux-engine.sh" )
result=$?
set -e
[[ $result == 20 ]]
grep -q 'usermod -aG docker wsl-user' "$SETUP_TEST_LOG"

mkdir -p "$fixture/scripts/setup" "$fixture/deployment/swarm/bin/linux-amd64" "$fixture/.venv/bin"
cp "$root/scripts/setup/unix-common.sh" "$fixture/scripts/setup/"
echo 'check_install_space() { :; }' > "$fixture/scripts/setup/disk-space.sh"
touch "$fixture/.release-bundle" "$fixture/release-manifest.json" "$fixture/deployment/swarm/bin/linux-amd64/secret-entrypoint"
cat > "$fixture/scripts/setup/linux-engine.sh" <<'EOF'
#!/usr/bin/env bash
[[ $EUID == 0 && $# == 0 ]]
echo engine-root >> "$SETUP_TEST_LOG"
EOF
cat > "$fixture/.venv/bin/python" <<'EOF'
#!/usr/bin/env bash
[[ $EUID == 0 ]]
printf 'python %s\n' "$*" >> "$SETUP_TEST_LOG"
if [[ $1 == -c && $2 == *settings_path* ]]; then echo "$SETUP_TEST_STATE/settings.json"; fi
if [[ ${2:-} == scripts.setup.maintenance_runtime ]]; then printf '%s\n' "${!#}"; fi
if [[ $1 == scripts/deploy.py ]]; then exit "${SETUP_TEST_DEPLOY_EXIT:-0}"; fi
if [[ ${2:-} == scripts.setup.verify_console ]]; then exit "${SETUP_TEST_VERIFY_EXIT:-0}"; fi
EOF
chmod +x "$fixture/.venv/bin/python"
export SETUP_TEST_STATE="$fixture/state"
export HOME="$fixture/home"
mkdir -p "$HOME"
source "$fixture/scripts/setup/unix-common.sh"
uv() { printf 'uv %s\n' "$*" >> "$SETUP_TEST_LOG"; }
sudo() { echo 'Unexpected nested sudo' >&2; return 99; }
docker() {
    [[ $EUID == 0 ]]
    printf 'docker %s\n' "$*" >> "$SETUP_TEST_LOG"
    if [[ " $* " == *' --format '* ]]; then echo linux/x86_64; fi
}
curl() { :; }
# Commands must not inherit another user's remote Docker selection.
export DOCKER_HOST=tcp://wrong:2375 DOCKER_CONFIG=/wrong DOCKER_CONTEXT=wrong
( setup_main debian -- --pairing-token '/path with spaces/token' )
grep -q '^engine-root$' "$SETUP_TEST_LOG"
grep -q 'scripts.deploy\|scripts/deploy.py install' "$SETUP_TEST_LOG"
grep -q -- '--pairing-token /path with spaces/token' "$SETUP_TEST_LOG"
[[ $(stat -c '%u:%g:%a' "$SETUP_TEST_STATE") == 0:0:700 ]]
! grep -q wrong "$SETUP_TEST_LOG"
# Preserve deployment failure and suppress the setup completion message.
export SETUP_TEST_DEPLOY_EXIT=7
result=0
( setup_main debian -- --yes ) > "$fixture/output" 2>&1 || result=$?
[[ $result == 7 ]]
! grep -q 'setup complete' "$fixture/output"
# A successful deployment still requires successful Console verification.
export SETUP_TEST_DEPLOY_EXIT=0 SETUP_TEST_VERIFY_EXIT=8
result=0
( setup_main debian -- --yes ) > "$fixture/output" 2>&1 || result=$?
[[ $result == 8 ]]
! grep -q 'setup complete' "$fixture/output"
echo 'Mocked Linux setup tests passed.'
