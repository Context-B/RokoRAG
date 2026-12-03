#!/usr/bin/env bash
# Check installation disk capacity decisions with complete, partial, and missing
# measurements.
set -euo pipefail
source "$(dirname "$0")/../scripts/setup/disk-space.sh"
df() { printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\nroot 200000000 0 %s 0%% /\n' "$available_kib"; }
du() {
    if [[ $3 == . ]]; then
        [[ -z $measured_bytes ]] || printf '%s\t.\n' "$measured_bytes"
        if (( du_status )); then echo 'du: temporary file disappeared during scan' >&2; fi
        return "$du_status"
    fi
    printf '0\t%s\n' "$3"
}
# With a complete scan, distinguish ample capacity from insufficient space.
measured_bytes=0 du_status=0
available_kib=$((43*1024*1024))
check_install_space /tmp . >/dev/null
available_kib=$((43*1024*1024 - 1))
if check_install_space /tmp . >/dev/null 2>&1; then
    echo 'Low disk space was accepted' >&2; exit 1
fi
# Run outside a conditional so set -e/pipefail catches the original scan failure.
measured_bytes=$((64*1073741824)) du_status=1
available_kib=$((12*1024*1024))
check_install_space /tmp . >/dev/null 2>&1
output=$(check_install_space /tmp . 2>&1)
[[ $output == *'incomplete storage measurement'* && $output == *'need 12 GiB free'* ]]
# A partial total may be usable, but the minimum free-space reserve still applies.
available_kib=$((11*1024*1024))
if check_install_space /tmp . >/dev/null 2>&1; then
    echo 'Partial scan bypassed minimum free space' >&2; exit 1
fi

# An absent or malformed total requires the conservative capacity reserve.
for measured_bytes in '' invalid; do
    available_kib=$((43*1024*1024))
    check_install_space /tmp . >/dev/null 2>&1
    output=$(check_install_space /tmp . 2>&1)
    [[ $output == *'counting 0 bytes'* && $output == *'need 43 GiB free'* ]]
    available_kib=$((42*1024*1024))
    if check_install_space /tmp . >/dev/null 2>&1; then
        echo 'Missing total bypassed conservative capacity reserve' >&2; exit 1
    fi
done

echo 'Installation disk preflight tests passed.'
