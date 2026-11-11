-- migrate:up
ALTER TABLE indexing.embedding_rebuild_jobs
    ADD COLUMN deleted_count bigint NOT NULL DEFAULT 0 CHECK (deleted_count >= 0);

-- migrate:down
ALTER TABLE indexing.embedding_rebuild_jobs DROP COLUMN deleted_count;
