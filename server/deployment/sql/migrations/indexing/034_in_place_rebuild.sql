-- migrate:up
ALTER TABLE indexing.embedding_rebuild_jobs
    ADD COLUMN in_place boolean NOT NULL DEFAULT false;

-- migrate:down
ALTER TABLE indexing.embedding_rebuild_jobs DROP COLUMN in_place;
