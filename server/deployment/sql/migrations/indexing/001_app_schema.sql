-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Indexed source files, chunks, and classification hints.

CREATE SCHEMA IF NOT EXISTS indexing;

CREATE TABLE IF NOT EXISTS indexing.documents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    folder_id uuid REFERENCES crawl.folders(id) ON DELETE SET NULL,
    file_path text NOT NULL UNIQUE,
    file_name text NOT NULL,
    file_hash text,
    file_size bigint,
    mime_type text,
    status text NOT NULL DEFAULT 'pending',
    last_seen_at timestamptz,
    processed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_documents_folder_id ON indexing.documents(folder_id);
CREATE INDEX IF NOT EXISTS idx_documents_status ON indexing.documents(status);
CREATE INDEX IF NOT EXISTS idx_documents_last_seen_at ON indexing.documents(last_seen_at);

CREATE TABLE IF NOT EXISTS indexing.document_chunks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id uuid NOT NULL REFERENCES indexing.documents(id) ON DELETE CASCADE,
    chunk_index integer NOT NULL,
    chunk_text text NOT NULL,
    embedding public.vector,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (document_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_document_chunks_document_id ON indexing.document_chunks(document_id);

CREATE TABLE IF NOT EXISTS indexing.document_classifications (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id uuid NOT NULL REFERENCES indexing.documents(id) ON DELETE CASCADE,
    classification_type text NOT NULL,
    classification_value text NOT NULL,
    confidence numeric(5,4),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_document_classifications_document_id ON indexing.document_classifications(document_id);

-- migrate:down

-- Baseline migrations are forward-only for now.
