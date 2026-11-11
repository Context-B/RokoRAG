#!/bin/bash
set -euo pipefail

# The entrypoint's temporary server has pg_tde preloaded, but WAL encryption
# starts only after the principal key is configured and the final server starts.
for database in "$POSTGRES_DB" template1; do
    psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$database" <<'SQL'
CREATE EXTENSION IF NOT EXISTS pg_tde;
SQL
done
psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
SELECT pg_tde_add_global_key_provider_file('rokorag-native', '/run/rokorag-keys/tde.keyring');
SELECT pg_tde_set_default_key_using_global_key_provider('rokorag-v1', 'rokorag-native');
ALTER SYSTEM SET pg_tde.wal_encrypt = on;
ALTER SYSTEM SET default_table_access_method = 'tde_heap';
ALTER SYSTEM SET pg_tde.enforce_encryption = on;
ALTER DATABASE postgres SET default_table_access_method = 'heap';
ALTER DATABASE postgres SET pg_tde.enforce_encryption = off;
SQL
