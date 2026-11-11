-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Dynamic sources use their UUID as their sole machine identity. Migration 005
-- existed briefly with a separate source_key, so remove it for databases that
-- applied that version before the UUID-only model was adopted.

DROP INDEX IF EXISTS crawl.uq_storage_sources_key;
ALTER TABLE crawl.storage_sources
    DROP CONSTRAINT IF EXISTS ck_storage_sources_key;
ALTER TABLE crawl.storage_sources
    DROP COLUMN IF EXISTS source_key;

-- migrate:down

ALTER TABLE crawl.storage_sources
    ADD COLUMN IF NOT EXISTS source_key text;
UPDATE crawl.storage_sources
SET source_key = id::text
WHERE source_key IS NULL;
ALTER TABLE crawl.storage_sources
    ALTER COLUMN source_key SET NOT NULL;
ALTER TABLE crawl.storage_sources
    ADD CONSTRAINT ck_storage_sources_key
        CHECK (source_key ~ '^[a-z0-9][a-z0-9_-]{0,62}$');
CREATE UNIQUE INDEX IF NOT EXISTS uq_storage_sources_key
    ON crawl.storage_sources (lower(source_key));
