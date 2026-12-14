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
# Existing containers can still carry the previous release's GiB environment.
mib=${ROKORAG_POSTGRES_MEMORY_MIB:-}
if [[ -z $mib && -n ${ROKORAG_POSTGRES_MEMORY_GIB:-} ]]; then
    [[ $ROKORAG_POSTGRES_MEMORY_GIB =~ ^[1-9][0-9]*$ ]] || exit 1
    mib=$((ROKORAG_POSTGRES_MEMORY_GIB * 1024))
fi
if [[ -n $mib ]]; then
    # PGTune mixed workload, PostgreSQL 18/Linux, neutral database size.
    # Read the cluster's connection and parallel worker limits on every start.
    # A fresh cluster uses the image defaults until initdb creates its config.
    [[ $mib =~ ^[1-9][0-9]*$ ]] || exit 1
    config=(-D "$PGDATA")
    if [[ ! -s "$PGDATA/PG_VERSION" ]]; then
        config=(-D /tmp -c config_file=/dev/null)
    fi
    connections=$(gosu postgres postgres "${config[@]}" -C max_connections)
    workers=$(gosu postgres postgres "${config[@]}" -C max_parallel_workers)
    shared=$((mib / 4))
    work=$(((mib - shared) / (6 * (connections + workers))))
    maintenance=$((mib / 16))
    (( work >= 4 )) || work=4
    # PostgreSQL requires at least 1 MiB for maintenance work.
    (( maintenance >= 1 )) || maintenance=1
    (( maintenance <= 8192 )) || maintenance=8192
    set -- "$@" -c "shared_buffers=${shared}MB" -c "effective_cache_size=$((3 * mib / 4))MB" \
        -c "maintenance_work_mem=${maintenance}MB" -c "work_mem=${work}MB"
    # A background vacuum worker otherwise inherits the full maintenance budget.
    if (( maintenance > 1024 )); then set -- "$@" -c autovacuum_work_mem=1GB; fi
fi
exec /entrypoint.sh "$@"
