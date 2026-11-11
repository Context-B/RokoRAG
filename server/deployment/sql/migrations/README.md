# Service Migrations

Each service-owned schema has its own folder here.

Dbmate runs inside the `one-time-db-migrate` container. The container applies each folder independently and tracks each service in its own migration table.

For production, build and run the versioned `rokorag-db-migrate` image once per release. The image contains dbmate, this manifest, and the SQL migration folders.

Current baseline migrations:

- `global-db/001_bootstrap.sql` tracks in `public.schema_migrations_global`
- `global-db/002_keycloak_schema.sql` creates the schema owned and migrated by Keycloak
- `admin/001_app_schema.sql` through `admin/008_connection_login_origins.sql` track in `admin.schema_migrations`
- `crawl/001_app_schema.sql` through `crawl/011_sync_retry_policy.sql` track in `crawl.schema_migrations`
- `queue/001_app_schema.sql` tracks in `queue.schema_migrations`
- `ai/001_app_schema.sql` through `ai/022_local_chatgpt_setup.sql` track in `ai.schema_migrations`; migration 013 expands provider constraints, 014 stores optional character-based embedding chunk sizes, and 015 stores the configurable reference-token target (default 400).
- `indexing/001_app_schema.sql` through `indexing/037_collections.sql` track in `indexing.schema_migrations`; 030 adds resettable chunk-size rejection counters and 031 separates durable text, versioned indexes, replacement jobs, and retention. Migration 031 requires quiesced database consumers and updated API, Console, and workers; downgrade requires a pre-upgrade backup.
- `ops/001_app_schema.sql` through `ops/002_native_pairing.sql` tracks in `ops.schema_migrations`
- `litellm/001_app_schema.sql` and `litellm/002_unique_deployment_names.sql` are retained historical migrations. Bifrost uses the authoritative `ai.model_sources` and `ai.model_deployments` registry; it does not run Prisma migrations or use the old LiteLLM tables. Existing tables are preserved.

Run all migrations in dependency order:

```shell
uv run python scripts/deploy.py update
```

Deployment makes PostgreSQL ready, runs the migration image as a Swarm job,
then starts dependent application services. An update can also update application
images and settings; it is not a migrations-only command.

Check deployment services and completed setup jobs:

```shell
uv run python scripts/deploy.py status
```

For individual SQL migration versions, inspect the service-owned migration tables
in PostgreSQL; deployment status reports job completion rather than each SQL version.

The service order and migration table names are declared in `deployment/sql/dbmate.toml`.

The script applies services in this order:

1. `global-db`
2. `admin`
3. `crawl`
4. `queue`
5. `ai`
6. `indexing`
7. `ops`
8. `litellm`

Version-to-version migrations should live under the owning service folder.
