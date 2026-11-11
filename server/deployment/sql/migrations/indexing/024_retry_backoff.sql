-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE indexing.bulk_index_jobs
    ADD COLUMN retry_after_at timestamptz,
    ADD COLUMN retry_epoch bigint NOT NULL DEFAULT 0;

-- migrate:down
ALTER TABLE indexing.bulk_index_jobs DROP COLUMN retry_after_at, DROP COLUMN retry_epoch;
