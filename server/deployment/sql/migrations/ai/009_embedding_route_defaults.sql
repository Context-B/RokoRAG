-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

-- Application writers supply the default for the selected route explicitly.
-- Preserve all existing saved batch sizes.
ALTER TABLE ai.embedding_profiles ALTER COLUMN embedding_batch_size DROP DEFAULT;

-- migrate:down
ALTER TABLE ai.embedding_profiles ALTER COLUMN embedding_batch_size SET DEFAULT 64;
