-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE ai.embedding_profiles
    ADD COLUMN embedding_batch_size integer NOT NULL DEFAULT 64;

ALTER TABLE ai.embedding_profiles
    ADD CONSTRAINT chk_embedding_profiles_batch_size
    CHECK (embedding_batch_size BETWEEN 1 AND 256);

-- migrate:down
ALTER TABLE ai.embedding_profiles
    DROP CONSTRAINT IF EXISTS chk_embedding_profiles_batch_size;

ALTER TABLE ai.embedding_profiles
    DROP COLUMN IF EXISTS embedding_batch_size;
