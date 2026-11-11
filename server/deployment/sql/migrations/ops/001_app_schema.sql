-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Operational processing history.

CREATE SCHEMA IF NOT EXISTS ops;

CREATE TABLE IF NOT EXISTS ops.processing_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id uuid REFERENCES indexing.documents(id) ON DELETE SET NULL,
    queue_item_id uuid REFERENCES queue.queue_items(id) ON DELETE SET NULL,
    event_type text NOT NULL,
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_processing_events_document_id ON ops.processing_events(document_id);
CREATE INDEX IF NOT EXISTS idx_processing_events_queue_item_id ON ops.processing_events(queue_item_id);

-- migrate:down

-- Baseline migrations are forward-only for now.
