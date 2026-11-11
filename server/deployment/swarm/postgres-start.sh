#!/bin/bash
set -euo pipefail

# The host loader retrieves the original key from Native into tmpfs,noswap.
# On reboot Docker can start before Native is reachable; never run initdb without it.
for attempt in {1..30}; do
    test -s /run/rokorag-keys/tde.keyring && break
    sleep 2
done
test -s /run/rokorag-keys/tde.keyring || {
    echo 'Native TDE key is not available. Waiting for the host key loader; no database changes made.' >&2
    exit 1
}
if [ -s "$PGDATA/PG_VERSION" ] && [ ! -s "$PGDATA/pg_tde/1664_providers" ]; then
    echo 'Existing database is not initialized for TDE. Explicitly reset development data; no automatic conversion is provided.' >&2
    exit 1
fi
exec /entrypoint.sh "$@"
