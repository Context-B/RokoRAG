-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE indexing.bulk_index_jobs
    ADD COLUMN discovery_completed_at timestamptz,
    ADD COLUMN scan_checkpoint jsonb,
    ADD COLUMN checkpoint_count bigint NOT NULL DEFAULT 0;

-- Completion receipts, not a task queue. No pending work is stored here.
CREATE TABLE indexing.file_task_results (
    message_id uuid PRIMARY KEY,
    file_path text NOT NULL,
    job_id uuid REFERENCES indexing.bulk_index_jobs(id) ON DELETE CASCADE,
    scan_id uuid,
    result jsonb NOT NULL,
    completed_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX file_task_results_job ON indexing.file_task_results(job_id);

-- migrate:down
DROP TABLE indexing.file_task_results;
ALTER TABLE indexing.bulk_index_jobs
    DROP COLUMN discovery_completed_at,
    DROP COLUMN scan_checkpoint,
    DROP COLUMN checkpoint_count;
