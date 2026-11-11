#!/usr/bin/env bash
# Conservative installation reserves, not a prediction of indexed-data growth.
check_install_space() {
    local bundle=$1 docker_root=${2:-/var/lib/docker}
    local gib=1073741824 archive_bytes=0 archive image_reserve
    while IFS= read -r -d '' archive; do
        archive_bytes=$((archive_bytes + $(stat -c %s "$archive")))
    done < <(find "$bundle" -maxdepth 3 -type f -name '*.tar' -print0)
    image_reserve=$((32*gib + 2*archive_bytes))
    (( image_reserve >= 64*gib )) || image_reserve=$((64*gib))
    echo 'Installation space requirements (conservative capacity estimate):'
    echo '  Docker image storage: at least 64 GiB; larger bundled archives increase this reserve.'
    echo '  Existing Docker storage counts toward capacity; at least 8 GiB free image working space is required on reruns.'
    echo '  Installer/Python runtime: 4 GiB. Indexed documents, models, and backups need additional space.'
    local path existing device available needed used failed=0
    local -A required=() free=() locations=() allocated=() image_fs=()
    for path in "$docker_root" /var/lib/containerd "$bundle" /opt/rokorag /root/.local; do
        existing=$path
        while [[ ! -e $existing ]]; do existing=$(dirname "$existing"); done
        read -r device available < <(df -Pk "$existing" | awk 'END {print $1, $4}')
        [[ -n $device && $available =~ ^[0-9]+$ ]] || { echo "Cannot determine free space for $path" >&2; return 1; }
        free[$device]=$((available*1024))
        locations[$device]="${locations[$device]:-} $path"
        if [[ $path == "$docker_root" || $path == /var/lib/containerd ]]; then
            # Docker/containerd share the image reserve when on the same filesystem.
            needed=$image_reserve
            image_fs[$device]=1
            used=0
            if [[ -d $path ]]; then
                echo "  Measuring existing image storage at $path..."
                # Live Docker volumes can lose temporary files during the scan.
                # A partial total undercounts usage, keeping the reserve conservative.
                if ! used=$(du -sx -B1 "$path" | awk '{print $1}') || [[ ! $used =~ ^[0-9]+$ ]]; then
                    [[ $used =~ ^[0-9]+$ ]] || used=0
                    echo "Warning: incomplete storage measurement at $path; counting $used bytes toward capacity and retaining the free-space check." >&2
                fi
            fi
            allocated[$device]=$(( ${allocated[$device]:-0} + used ))
        else
            needed=$((4*gib))
        fi
        (( ${required[$device]:-0} >= needed )) || required[$device]=$needed
    done
    for device in "${!required[@]}"; do
        needed=${required[$device]}
        # Image filesystems also need runtime/operating headroom.
        if [[ ${image_fs[$device]:-0} == 1 ]]; then
            needed=$((image_reserve - ${allocated[$device]:-0}))
            (( needed >= 8*gib )) || needed=$((8*gib))
            needed=$((needed+4*gib))
        fi
        printf '  %s:%s - need %s GiB free; available %s GiB\n' "$device" "${locations[$device]}" "$(((needed+gib-1)/gib))" "$((free[$device]/gib))"
        if (( free[$device] < needed )); then failed=1; fi
    done
    if (( failed )); then
        echo 'Insufficient installation space. Expand the listed filesystem or free space, then rerun setup. No application data was deleted.' >&2
        return 1
    fi
}
