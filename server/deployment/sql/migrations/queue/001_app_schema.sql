-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Queue work item pointers and exhausted failures.

CREATE SCHEMA IF NOT EXISTS queue;

CREATE TABLE IF NOT EXISTS queue.queue_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_type text NOT NULL,
    source_ref text NOT NULL,
    operation text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    status text NOT NULL DEFAULT 'pending',
    attempt_count integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_queue_items_status ON queue.queue_items(status);
CREATE INDEX IF NOT EXISTS idx_queue_items_next_attempt_at ON queue.queue_items(next_attempt_at);

CREATE TABLE IF NOT EXISTS queue.queue_failures (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    queue_item_id uuid NOT NULL REFERENCES queue.queue_items(id) ON DELETE CASCADE,
    failed_at timestamptz NOT NULL DEFAULT now(),
    error_message text NOT NULL,
    error_details jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_queue_failures_queue_item_id ON queue.queue_failures(queue_item_id);

-- migrate:down

-- Baseline migrations are forward-only for now.
