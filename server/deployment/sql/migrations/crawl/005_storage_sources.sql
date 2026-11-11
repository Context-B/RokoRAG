-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Storage sources are deployment/mount concerns. Watched folders are relative
-- indexing scopes beneath a source and do not themselves grant mount access.

CREATE TABLE IF NOT EXISTS crawl.storage_sources (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    display_name text NOT NULL,
    source_type text NOT NULL,
    runtime_path text NOT NULL,
    source_location text,
    auth_mode text NOT NULL DEFAULT 'none',
    secret_reference text,
    is_active boolean NOT NULL DEFAULT true,
    health_status text NOT NULL DEFAULT 'unknown',
    health_message text,
    last_checked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_storage_sources_type
        CHECK (source_type IN ('local_bind', 'smb', 'nfs')),
    CONSTRAINT ck_storage_sources_auth_mode
        CHECK (auth_mode IN ('none', 'password', 'kerberos', 'sec_sys')),
    CONSTRAINT ck_storage_sources_health
        CHECK (health_status IN ('unknown', 'healthy', 'unavailable', 'error')),
    CONSTRAINT ck_storage_sources_runtime_path
        CHECK (runtime_path LIKE '/data/rokorag/sources/%')
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_storage_sources_runtime_path
    ON crawl.storage_sources (runtime_path);
CREATE UNIQUE INDEX IF NOT EXISTS uq_storage_sources_smb_location
    ON crawl.storage_sources (lower(source_location))
    WHERE source_type = 'smb' AND is_active;
CREATE UNIQUE INDEX IF NOT EXISTS uq_storage_sources_nfs_location
    ON crawl.storage_sources (source_location)
    WHERE source_type = 'nfs' AND is_active;

INSERT INTO crawl.storage_sources (
    display_name,
    source_type,
    runtime_path,
    health_status
)
VALUES (
    'Local files',
    'local_bind',
    '/data/rokorag/sources/local',
    'unknown'
)
ON CONFLICT DO NOTHING;

ALTER TABLE crawl.folders
    ADD COLUMN IF NOT EXISTS source_id uuid;

UPDATE crawl.folders
SET source_id = (
    SELECT id
    FROM crawl.storage_sources
    WHERE source_type = 'local_bind'
      AND runtime_path = '/data/rokorag/sources/local'
    LIMIT 1
)
WHERE source_id IS NULL;

ALTER TABLE crawl.folders
    ALTER COLUMN source_id SET NOT NULL;

ALTER TABLE crawl.folders
    ADD CONSTRAINT fk_crawl_folders_storage_source
    FOREIGN KEY (source_id) REFERENCES crawl.storage_sources(id) ON DELETE RESTRICT;

ALTER TABLE crawl.folders
    DROP CONSTRAINT IF EXISTS folders_folder_path_key;
DROP INDEX IF EXISTS crawl.uq_crawl_folders_relative_path;

CREATE UNIQUE INDEX IF NOT EXISTS uq_crawl_folders_source_relative_path
    ON crawl.folders (source_id, lower(relative_path));

-- migrate:down

DROP INDEX IF EXISTS crawl.uq_crawl_folders_source_relative_path;
CREATE UNIQUE INDEX IF NOT EXISTS uq_crawl_folders_relative_path
    ON crawl.folders (lower(relative_path))
    WHERE relative_path IS NOT NULL;
ALTER TABLE crawl.folders
    DROP CONSTRAINT IF EXISTS fk_crawl_folders_storage_source;
ALTER TABLE crawl.folders
    DROP COLUMN IF EXISTS source_id;
DROP TABLE IF EXISTS crawl.storage_sources;
