#!/usr/bin/env bash
# Check argument forwarding, exit status propagation, and prerequisite-only behavior
# in Unix setup.
# Mocked orchestration tests: no downloads, sudo, Docker, or package installs.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
mkdir -p "$fixture/scripts/setup" "$fixture/deployment/swarm/bin/linux-amd64" "$fixture/.venv/bin"
cp "$root/scripts/setup/unix-common.sh" "$fixture/scripts/setup/"
touch "$fixture/deployment/swarm/bin/linux-amd64/manifest.json" "$fixture/deployment/swarm/bin/linux-amd64/secret-entrypoint"
export SETUP_TEST_LOG="$fixture/commands" SETUP_TEST_EXIT=0
cat > "$fixture/.venv/bin/python" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$@" >> "$SETUP_TEST_LOG"
if [[ $1 == scripts/deploy.py ]]; then exit "$SETUP_TEST_EXIT"; fi
EOF
chmod +x "$fixture/.venv/bin/python"
source "$fixture/scripts/setup/unix-common.sh"
# Linux non-root setup forwards all arguments through a single elevation.
sudo() { printf '%s\n' "$@" >> "$SETUP_TEST_LOG"; return 37; }
set +e
( setup_main debian --prerequisites-only --image-repository-prefix registry.example/team -- --pairing-token '/path with spaces/token' )
code=$?
set -e
[[ $code == 37 ]]
grep -qx -- '-H' "$SETUP_TEST_LOG"
grep -qx -- '--prerequisites-only' "$SETUP_TEST_LOG"
grep -qx '/path with spaces/token' "$SETUP_TEST_LOG"
unset -f sudo
rm "$SETUP_TEST_LOG"
uname() { if [[ ${1:-} == -s ]]; then echo Darwin; else echo x86_64; fi; }
brew() { if [[ ${1:-} == --prefix ]]; then echo /mock/brew; fi; }
docker() { if [[ " $* " == *' --format '* ]]; then echo linux/x86_64; fi; }
uv() { echo "uv $*" >> "$SETUP_TEST_LOG"; }
export HOME="$fixture/home"
mkdir -p "$HOME/.docker/cli-plugins"
# Avoid writing links to a real Homebrew installation.
touch "$HOME/.docker/cli-plugins/docker-compose"
# Preserve the token path as one argument and use the two-machine topology.
( setup_main mac -- --pairing-token '/path with spaces/token' )
grep -qx '/path with spaces/token' "$SETUP_TEST_LOG"
grep -qx 'two-machine' "$SETUP_TEST_LOG"
# Return the underlying deployment error to the macOS caller.
export SETUP_TEST_EXIT=7
set +e
( set -e; setup_main mac -- --yes )
code=$?
set -e
[[ $code == 7 ]] || { echo "Lost deployment exit status: $code"; exit 1; }
rm "$SETUP_TEST_LOG"
# Prerequisite-only mode must stop before deployment.
( setup_main mac --prerequisites-only )
if grep -q scripts/deploy.py "$SETUP_TEST_LOG"; then echo 'Prerequisite-only invoked deployment'; exit 1; fi
echo 'Mocked shell setup tests passed.'
