-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

-- Artifacts only: execution, retries and handoffs belong to Temporal.
DROP TABLE indexing.parsed_documents;
ALTER TABLE indexing.bulk_index_jobs DROP COLUMN progress_receipts;
CREATE TABLE indexing.pipeline_chunks (
    generation_id uuid NOT NULL,
    chunk_index integer NOT NULL CHECK (chunk_index >= 0),
    chunk_text text NOT NULL,
    embedding jsonb,
    PRIMARY KEY (generation_id, chunk_index)
);

-- migrate:down
DROP TABLE indexing.pipeline_chunks;
ALTER TABLE indexing.bulk_index_jobs ADD COLUMN progress_receipts jsonb NOT NULL DEFAULT '{}';
CREATE TABLE indexing.parsed_documents (
    generation_id uuid PRIMARY KEY,
    request_fingerprint text NOT NULL,
    parser text NOT NULL,
    chunks jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    consumed_at timestamptz
);
CREATE INDEX parsed_documents_consumed ON indexing.parsed_documents(consumed_at) WHERE consumed_at IS NOT NULL;
