#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]] || exit 1
changed=false
if ! id rokorag >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash rokorag
fi
touch /etc/wsl.conf
# Refuse ambiguous settings before changing the distribution configuration.
awk '
/^[[:space:]]*\[/ {
  section=$0; sub(/^[[:space:]]*\[/,"",section); sub(/\].*$/,"",section)
  if ((section=="boot" || section=="user") && ++sections[section]>1) bad=1
}
(section=="boot" && /^[[:space:]]*systemd[[:space:]]*=/) ||
(section=="user" && /^[[:space:]]*default[[:space:]]*=/) {
  if (++keys[section]>1) bad=1
}
END {exit bad}
' /etc/wsl.conf || { echo 'Duplicate boot/user settings in /etc/wsl.conf; resolve them before setup.' >&2; exit 1; }
# Merge only missing boot/user settings. Never rewrite unrelated configuration.
# Existing non-root default users are retained.
merge_setting() {
    local section=$1 key=$2 value=$3
    awk -v section="$section" -v key="$key" -v value="$value" '
    BEGIN { inside=0; found=0; seen=0 }
    /^[[:space:]]*\[/ {
      if(inside && !found) { print key "=" value; found=1 }
      heading=$0; sub(/^[[:space:]]*\[/,"",heading); sub(/\].*$/,"",heading)
      inside=(heading==section); if(inside) seen=1
    }
    inside && $0 ~ "^[[:space:]]*" key "[[:space:]]*=" { print key "=" value; found=1; next }
    { print }
    END { if(!seen) print "[" section "]"; if(!found) print key "=" value }
    ' /etc/wsl.conf > /etc/wsl.conf.rokorag
    if ! cmp -s /etc/wsl.conf /etc/wsl.conf.rokorag; then
        cp -p /etc/wsl.conf /etc/wsl.conf.rokorag-backup
        cat /etc/wsl.conf.rokorag > /etc/wsl.conf
        changed=true
    fi
    rm -f /etc/wsl.conf.rokorag
}
merge_setting boot systemd true
if ! awk '/^[[:space:]]*\[/ {heading=$0; sub(/^[[:space:]]*\[/,"",heading); sub(/\].*$/,"",heading); inside=(heading=="user")}
inside && /^[[:space:]]*default[[:space:]]*=/ {
  value=$0; sub(/^[^=]*=[[:space:]]*/,"",value); sub(/[[:space:]]*[#;].*$/,"",value); sub(/[[:space:]]*$/,"",value)
  if(value!="" && value!="root") found=1
} END{exit !found}' /etc/wsl.conf; then
    merge_setting user default rokorag
fi
if $changed || [[ $(ps -p 1 -o comm=) != systemd ]]; then echo ROKORAG_RESTART_REQUIRED; fi
