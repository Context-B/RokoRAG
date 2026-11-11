-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Durable state for full-scope update and forced re-index operations. Candidate
-- files are staged transactionally before child Workflows are started, retaining
-- the fail-closed inventory boundary without holding the inventory in memory.

CREATE TABLE IF NOT EXISTS indexing.bulk_index_jobs (
    id uuid PRIMARY KEY,
    workflow_id text,
    run_number integer NOT NULL DEFAULT 1,
    mode text NOT NULL CHECK (mode IN ('update', 'force')),
    status text NOT NULL CHECK (
        status IN (
            'queued', 'preparing', 'running', 'cancel_requested',
            'cancelled', 'completed', 'failed'
        )
    ),
    roots jsonb NOT NULL,
    glob_patterns jsonb NOT NULL,
    availability_marker text,
    discovered_count bigint NOT NULL DEFAULT 0,
    upsert_count bigint NOT NULL DEFAULT 0,
    delete_count bigint NOT NULL DEFAULT 0,
    completed_count bigint NOT NULL DEFAULT 0,
    indexed_count bigint NOT NULL DEFAULT 0,
    unchanged_count bigint NOT NULL DEFAULT 0,
    unsupported_count bigint NOT NULL DEFAULT 0,
    deleted_count bigint NOT NULL DEFAULT 0,
    failed_count bigint NOT NULL DEFAULT 0,
    error_message text,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    completed_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_bulk_index_jobs_created_at
    ON indexing.bulk_index_jobs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_bulk_index_jobs_status
    ON indexing.bulk_index_jobs(status);

CREATE TABLE IF NOT EXISTS indexing.bulk_index_job_items (
    id bigserial PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES indexing.bulk_index_jobs(id) ON DELETE CASCADE,
    operation text NOT NULL CHECK (operation IN ('upsert', 'delete')),
    file_path text NOT NULL,
    matched_pattern text,
    source_modified_ns bigint,
    force_reindex boolean NOT NULL DEFAULT false,
    note text,
    status text NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'completed', 'failed', 'cancelled')
    ),
    result_status text,
    error_message text,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (job_id, operation, file_path)
);

CREATE INDEX IF NOT EXISTS idx_bulk_index_job_items_pending
    ON indexing.bulk_index_job_items(job_id, id)
    WHERE status = 'pending';

-- migrate:down

DROP TABLE IF EXISTS indexing.bulk_index_job_items;
DROP TABLE IF EXISTS indexing.bulk_index_jobs;
