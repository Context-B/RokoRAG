-- migrate:up
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE TABLE indexing.search_index_jobs (
    name text PRIMARY KEY,
    version_id uuid,
    purpose text NOT NULL,
    definition text NOT NULL,
    installed_definition text,
    owned boolean NOT NULL DEFAULT false,
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','building','ready','failed','unsupported')),
    started_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    error text NOT NULL DEFAULT ''
);
CREATE TABLE indexing.search_acceleration_settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    exact_only boolean NOT NULL DEFAULT false
);
INSERT INTO indexing.search_acceleration_settings DEFAULT VALUES;
CREATE TABLE indexing.search_timings (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    request_id uuid NOT NULL,
    mode text NOT NULL,
    reason text NOT NULL,
    embedding_ms double precision NOT NULL,
    database_ms double precision NOT NULL,
    authorization_ms double precision NOT NULL,
    total_ms double precision NOT NULL,
    succeeded boolean NOT NULL
);
-- migrate:down
-- Forward-only: concurrent indexes are managed by the background reconciler.
