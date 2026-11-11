-- migrate:up
ALTER TABLE ai.embedding_profiles ADD COLUMN chunk_target_tokens integer NOT NULL DEFAULT 400
    CHECK (chunk_target_tokens BETWEEN 32 AND 8192);

-- migrate:down
ALTER TABLE ai.embedding_profiles DROP COLUMN chunk_target_tokens;
