-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

CREATE TABLE indexing.embedding_rebuild_jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    target_profile jsonb NOT NULL,
    target_space text NOT NULL,
    status text NOT NULL CHECK (status IN ('queued','running','failed','completed','cancelled')),
    total_count bigint NOT NULL DEFAULT 0,
    completed_count bigint NOT NULL DEFAULT 0,
    error_message text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz
);
CREATE UNIQUE INDEX embedding_rebuild_one_pending ON indexing.embedding_rebuild_jobs ((true))
    WHERE status IN ('queued','running','failed');
CREATE TABLE indexing.embedding_rebuild_items (
    job_id uuid NOT NULL REFERENCES indexing.embedding_rebuild_jobs(id) ON DELETE CASCADE,
    document_id uuid NOT NULL REFERENCES indexing.documents(id) ON DELETE CASCADE,
    source_generation_id uuid,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','completed','failed')),
    error_message text,
    PRIMARY KEY (job_id, document_id)
);
CREATE INDEX embedding_rebuild_pending_items ON indexing.embedding_rebuild_items(job_id, status);
CREATE TABLE indexing.embedding_rebuild_chunks (
    job_id uuid NOT NULL REFERENCES indexing.embedding_rebuild_jobs(id) ON DELETE CASCADE,
    document_id uuid NOT NULL REFERENCES indexing.documents(id) ON DELETE CASCADE,
    chunk_index integer NOT NULL,
    chunk_text text NOT NULL,
    embedding public.vector NOT NULL,
    PRIMARY KEY (job_id, document_id, chunk_index)
);
CREATE TABLE indexing.embedding_rebuild_deferred (
    file_path text PRIMARY KEY,
    event jsonb NOT NULL,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','published')),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- migrate:down
DROP TABLE indexing.embedding_rebuild_deferred;
DROP TABLE indexing.embedding_rebuild_chunks;
DROP TABLE indexing.embedding_rebuild_items;
DROP TABLE indexing.embedding_rebuild_jobs;
