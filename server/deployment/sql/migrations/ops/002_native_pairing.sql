-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

CREATE TABLE ops.native_pairings (
    deployment text PRIMARY KEY,
    controller_id uuid NOT NULL UNIQUE,
    agent_instance_id uuid NOT NULL,
    agent_certificate_sha256 text NOT NULL,
    pairing_id uuid NOT NULL,
    controller_certificate_sha256 text NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT now()
);

-- migrate:down
DROP TABLE ops.native_pairings;
