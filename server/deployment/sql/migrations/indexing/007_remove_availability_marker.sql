-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


ALTER TABLE indexing.bulk_index_jobs
    DROP COLUMN IF EXISTS availability_marker;

-- migrate:down

ALTER TABLE indexing.bulk_index_jobs
    ADD COLUMN IF NOT EXISTS availability_marker text;
