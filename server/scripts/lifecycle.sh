#!/usr/bin/env bash
set -euo pipefail
action=$1
shift
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if [[ $EUID != 0 ]]; then exec sudo -H bash "$root/scripts/lifecycle.sh" "$action" "$@"; fi
config=/var/lib/rokorag/installations/rokorag/settings.json
[[ -f "$config" ]] || { echo 'No installed Docker application settings found. Run setup first.' >&2; exit 1; }
[[ -x "$root/.venv/bin/python" ]] || { echo 'Installation runtime is missing. Run setup to repair it.' >&2; exit 1; }
cd "$root"
case "$action" in
  start) exec .venv/bin/python -m scripts.start --config "$config" "$@" ;;
  stop) exec .venv/bin/python -m scripts.stop --config "$config" --mode scale --yes "$@" ;;
  restart) exec .venv/bin/python -m scripts.restart --config "$config" --all "$@" ;;
  reset) exec .venv/bin/python -m scripts.stop --config "$config" --mode reset "$@" ;;
  *) echo "Unknown lifecycle command: $action" >&2; exit 1 ;;
esac
