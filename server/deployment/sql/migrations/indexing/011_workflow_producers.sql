-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

CREATE TABLE indexing.workflow_producers (
    producer_instance_id uuid NOT NULL,
    producer_name text NOT NULL,
    hostname text NOT NULL,
    process_id integer NOT NULL,
    process_started_at timestamptz NOT NULL,
    first_submission_at timestamptz NOT NULL,
    last_submission_at timestamptz NOT NULL,
    submission_count bigint NOT NULL DEFAULT 0,
    accepted_count bigint NOT NULL DEFAULT 0,
    duplicate_count bigint NOT NULL DEFAULT 0,
    failed_count bigint NOT NULL DEFAULT 0,
    last_workflow_id text NOT NULL,
    last_workflow_type text NOT NULL,
    last_route text NOT NULL,
    last_source_monitor text,
    last_reason text,
    last_status text NOT NULL,
    PRIMARY KEY (producer_instance_id, producer_name)
);

CREATE INDEX workflow_producers_last_submission
    ON indexing.workflow_producers (last_submission_at DESC);

-- migrate:down
DROP TABLE indexing.workflow_producers;
