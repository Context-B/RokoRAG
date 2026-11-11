#!/usr/bin/env bash
# Debian and Ubuntu Docker-host installation.
set -euo pipefail
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/unix-common.sh"
setup_main debian "$@"
