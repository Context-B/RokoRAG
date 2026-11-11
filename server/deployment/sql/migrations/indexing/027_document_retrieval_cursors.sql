-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

CREATE TABLE indexing.document_retrieval_cursors (
    token_hash text PRIMARY KEY,
    document_id uuid NOT NULL,
    generation_id uuid NOT NULL,
    chunk_index integer NOT NULL CHECK (chunk_index >= 0),
    char_offset integer NOT NULL CHECK (char_offset >= 0),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '1 hour'
);
CREATE INDEX document_retrieval_cursors_expiry ON indexing.document_retrieval_cursors(expires_at);

-- migrate:down
DROP TABLE indexing.document_retrieval_cursors;
