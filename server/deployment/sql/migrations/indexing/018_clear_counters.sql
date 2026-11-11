-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE indexing.bulk_index_jobs ADD COLUMN counters_cleared boolean NOT NULL DEFAULT false;
-- migrate:down
ALTER TABLE indexing.bulk_index_jobs DROP COLUMN counters_cleared;
