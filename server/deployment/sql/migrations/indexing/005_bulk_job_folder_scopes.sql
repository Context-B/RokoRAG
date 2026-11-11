-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Preserve the exact folder/rule snapshot used to create a durable bulk job so
-- retries and resumes cannot silently adopt newer crawl configuration.

ALTER TABLE indexing.bulk_index_jobs
    ADD COLUMN IF NOT EXISTS folder_scopes jsonb NOT NULL DEFAULT '[]'::jsonb;

-- migrate:down

ALTER TABLE indexing.bulk_index_jobs
    DROP COLUMN IF EXISTS folder_scopes;
