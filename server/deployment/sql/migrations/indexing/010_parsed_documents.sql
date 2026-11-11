-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

CREATE TABLE indexing.parsed_documents (
 generation_id uuid PRIMARY KEY,
 request_fingerprint text NOT NULL,
 parser text NOT NULL,
 chunks jsonb NOT NULL CHECK (jsonb_typeof(chunks) = 'array'),
 created_at timestamptz NOT NULL DEFAULT now(),
 consumed_at timestamptz
);
CREATE INDEX parsed_documents_consumed ON indexing.parsed_documents(consumed_at) WHERE consumed_at IS NOT NULL;
-- migrate:down
DROP TABLE indexing.parsed_documents;
