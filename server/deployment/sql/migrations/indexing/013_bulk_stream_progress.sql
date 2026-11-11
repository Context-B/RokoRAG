-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


ALTER TABLE indexing.documents ADD COLUMN last_discovered_at timestamptz;

ALTER TABLE indexing.bulk_index_jobs
    ADD COLUMN scan_id uuid,
    ADD COLUMN scan_started_at timestamptz,
    ADD COLUMN traversal_completed_at timestamptz,
    ADD COLUMN progress_receipts jsonb NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN failure_samples jsonb NOT NULL DEFAULT '[]'::jsonb;

DROP TABLE indexing.bulk_index_job_items;

-- migrate:down
-- Forward-only: per-file job staging has been removed.
