#!/bin/sh
# Keep the official image. Refuse to start against an ordinary host directory.
set -eu
if ! awk '
  $5 == "/databasus-data/backups" {
    for (i = 7; i <= NF; i++) {
      if ($i == "-") {
        if ($(i+1) == ENVIRON["ROKORAG_BACKUP_MOUNT_FSTYPE"] &&
            $(i+2) == ENVIRON["ROKORAG_BACKUP_MOUNT_SOURCE"] &&
            ("," $6 ",") ~ /,rw,/) found = 1
      }
    }
  }
  END { exit !found }
' /proc/self/mountinfo; then
  echo 'Backup filesystem is missing, read-only or changed; local fallback is forbidden.' >&2
  exit 78
fi
case "$ROKORAG_BACKUP_MOUNT_FSTYPE" in
  nfs|nfs4|cifs|fuse.sshfs) ;;
  *) echo 'Unsupported backup filesystem.' >&2; exit 78 ;;
esac
exec /app/start.sh "$@"
