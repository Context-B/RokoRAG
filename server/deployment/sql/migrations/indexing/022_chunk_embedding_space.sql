-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE indexing.document_chunks ADD COLUMN embedding_space text;

-- migrate:down
ALTER TABLE indexing.document_chunks DROP COLUMN embedding_space;
