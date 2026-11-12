#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
for argument in "$@"; do
    if [[ $argument == --help || $argument == -h ]]; then
        cat "$root/scripts/restore-help.txt"
        exit 0
    fi
done
[[ $(uname -s) == Linux ]] || { echo 'Restore requires the Linux Docker host.' >&2; exit 1; }
if [[ $EUID != 0 ]]; then exec sudo -H bash "$root/scripts/restore.sh" "$@"; fi
[[ -x "$root/.venv/bin/python" ]] || { echo 'Restore runtime is missing. Use a complete installed release.' >&2; exit 1; }
export PYTHONPATH="$root${PYTHONPATH:+:$PYTHONPATH}"
exec "$root/.venv/bin/python" -m scripts.restore_backup "$@"
