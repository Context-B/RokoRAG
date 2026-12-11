-- migrate:up
-- Existing installations and fresh installations share the same initial policy.
CREATE TABLE indexing.file_size_settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    max_file_size_mb integer NOT NULL CHECK (max_file_size_mb > 0)
);
INSERT INTO indexing.file_size_settings (max_file_size_mb) VALUES (100);

ALTER TABLE indexing.activity_progress ADD COLUMN detail text;

ALTER TABLE indexing.embedding_rebuild_jobs ADD COLUMN size_skipped_count bigint NOT NULL DEFAULT 0,
    ADD COLUMN last_size_skip text;

-- migrate:down
ALTER TABLE indexing.embedding_rebuild_jobs DROP COLUMN size_skipped_count, DROP COLUMN last_size_skip;
ALTER TABLE indexing.activity_progress DROP COLUMN detail;
DROP TABLE indexing.file_size_settings;
