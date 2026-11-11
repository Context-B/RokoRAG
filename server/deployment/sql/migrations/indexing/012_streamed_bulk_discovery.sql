-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


ALTER TABLE indexing.bulk_index_job_items
    ADD COLUMN IF NOT EXISTS discovery_scan_id uuid;

CREATE INDEX IF NOT EXISTS idx_bulk_index_job_items_scan
    ON indexing.bulk_index_job_items(job_id, discovery_scan_id, operation, file_path);

-- migrate:down

DROP INDEX IF EXISTS indexing.idx_bulk_index_job_items_scan;
ALTER TABLE indexing.bulk_index_job_items
    DROP COLUMN IF EXISTS discovery_scan_id;
