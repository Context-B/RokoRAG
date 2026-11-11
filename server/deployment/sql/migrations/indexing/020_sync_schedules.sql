-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

CREATE TABLE indexing.sync_schedules (
 folder_id uuid PRIMARY KEY REFERENCES crawl.folders(id) ON DELETE CASCADE,
 config jsonb NOT NULL,
 enabled boolean NOT NULL,
 anchor_at timestamptz NOT NULL,
 next_run_at timestamptz NOT NULL,
 last_attempt_at timestamptz,
 last_result text,
 last_error text,
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sync_schedules_due ON indexing.sync_schedules(next_run_at) WHERE enabled;
-- migrate:down
DROP TABLE indexing.sync_schedules;
