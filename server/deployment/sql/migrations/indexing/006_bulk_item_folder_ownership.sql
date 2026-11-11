-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Carry the resolved watched-folder owner through durable item dispatch so the
-- indexed document can support folder-level totals without recomputing scope.

ALTER TABLE indexing.bulk_index_job_items
    ADD COLUMN IF NOT EXISTS folder_id uuid;

-- migrate:down

ALTER TABLE indexing.bulk_index_job_items
    DROP COLUMN IF EXISTS folder_id;
