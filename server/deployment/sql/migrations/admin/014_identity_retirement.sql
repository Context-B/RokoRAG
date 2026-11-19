-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC
-- migrate:up
CREATE TABLE admin.identity_retirement_login (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    subject text NOT NULL,
    verified_at timestamptz NOT NULL
);
-- migrate:down
-- Forward-only: never erase retirement evidence on downgrade.
