-- migrate:up
ALTER TABLE ai.embedding_profiles ADD COLUMN chunk_chars integer
    CHECK (chunk_chars BETWEEN 32 AND 32768);

-- migrate:down
ALTER TABLE ai.embedding_profiles DROP COLUMN chunk_chars;
