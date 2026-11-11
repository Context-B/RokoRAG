-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

CREATE TABLE indexing.activity_progress (
 workflow_id text NOT NULL, run_id text NOT NULL, activity_id text NOT NULL,
 attempt integer NOT NULL, file_path text NOT NULL, bulk_job_id uuid,
 stage text NOT NULL, parser text, completed_chunks integer, chunk_count integer,
 started_at timestamptz NOT NULL DEFAULT now(), stage_started_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
 PRIMARY KEY (workflow_id, run_id, activity_id)
);
CREATE INDEX activity_progress_updated ON indexing.activity_progress(updated_at DESC);
-- migrate:down
DROP TABLE indexing.activity_progress;
