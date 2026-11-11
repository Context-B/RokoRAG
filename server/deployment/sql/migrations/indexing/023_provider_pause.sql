-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE indexing.bulk_index_jobs ADD COLUMN provider_paused boolean NOT NULL DEFAULT false;

-- migrate:down
ALTER TABLE indexing.bulk_index_jobs DROP COLUMN provider_paused;
