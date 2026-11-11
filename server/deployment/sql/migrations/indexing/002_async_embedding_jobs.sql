-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Tracks the newest asynchronous embedding job for each document. Workers use
-- this token to prevent a stale or redelivered job from overwriting newer data.

ALTER TABLE indexing.documents
    ADD COLUMN IF NOT EXISTS embedding_job_id uuid;

CREATE INDEX IF NOT EXISTS idx_documents_embedding_job_id
    ON indexing.documents(embedding_job_id);

-- migrate:down

DROP INDEX IF EXISTS indexing.idx_documents_embedding_job_id;
ALTER TABLE indexing.documents DROP COLUMN IF EXISTS embedding_job_id;
