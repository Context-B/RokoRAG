-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Watched folders are addressed relative to one deployment-owned canonical
-- source root. The recorded filesystem identity detects a disappeared or
-- replaced mount without writing marker files into read-only source storage.

ALTER TABLE crawl.folders
    ADD COLUMN IF NOT EXISTS relative_path text;
ALTER TABLE crawl.folders
    ADD COLUMN IF NOT EXISTS filesystem_device_id text;
ALTER TABLE crawl.folders
    ADD COLUMN IF NOT EXISTS filesystem_directory_id text;
ALTER TABLE crawl.folders
    ADD COLUMN IF NOT EXISTS identity_recorded_at timestamptz;

CREATE UNIQUE INDEX IF NOT EXISTS uq_crawl_folders_relative_path
    ON crawl.folders (lower(relative_path))
    WHERE relative_path IS NOT NULL;

-- migrate:down

DROP INDEX IF EXISTS crawl.uq_crawl_folders_relative_path;
ALTER TABLE crawl.folders DROP COLUMN IF EXISTS identity_recorded_at;
ALTER TABLE crawl.folders DROP COLUMN IF EXISTS filesystem_directory_id;
ALTER TABLE crawl.folders DROP COLUMN IF EXISTS filesystem_device_id;
ALTER TABLE crawl.folders DROP COLUMN IF EXISTS relative_path;
