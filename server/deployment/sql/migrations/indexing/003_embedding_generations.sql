-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- A generation token prevents delayed queue results from an older indexing run
-- from overwriting a newer document version.

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'indexing'
          AND table_name = 'documents'
          AND column_name = 'embedding_job_id'
    ) THEN
        ALTER TABLE indexing.documents
            RENAME COLUMN embedding_job_id TO embedding_generation_id;
    END IF;
END $$;

ALTER TABLE indexing.documents
    ADD COLUMN IF NOT EXISTS source_modified_ns bigint,
    ADD COLUMN IF NOT EXISTS indexed_source_modified_ns bigint,
    ADD COLUMN IF NOT EXISTS expected_chunk_count integer;

ALTER TABLE indexing.document_chunks
    ADD COLUMN IF NOT EXISTS embedding_generation_id uuid;

DROP INDEX IF EXISTS indexing.idx_documents_embedding_job_id;
CREATE INDEX IF NOT EXISTS idx_documents_embedding_generation_id
    ON indexing.documents(embedding_generation_id);
CREATE INDEX IF NOT EXISTS idx_document_chunks_embedding_generation_id
    ON indexing.document_chunks(embedding_generation_id);

-- migrate:down

DROP INDEX IF EXISTS indexing.idx_document_chunks_embedding_generation_id;
DROP INDEX IF EXISTS indexing.idx_documents_embedding_generation_id;
ALTER TABLE indexing.document_chunks DROP COLUMN IF EXISTS embedding_generation_id;
ALTER TABLE indexing.documents
    DROP COLUMN IF EXISTS expected_chunk_count,
    DROP COLUMN IF EXISTS indexed_source_modified_ns,
    DROP COLUMN IF EXISTS source_modified_ns;
ALTER TABLE indexing.documents
    RENAME COLUMN embedding_generation_id TO embedding_job_id;
CREATE INDEX IF NOT EXISTS idx_documents_embedding_job_id
    ON indexing.documents(embedding_job_id);
