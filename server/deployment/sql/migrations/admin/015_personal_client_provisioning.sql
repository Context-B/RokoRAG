-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC
-- migrate:up
-- Records which Personal sign-in clients the deployment host has provisioned in
-- Keycloak and for which address. Console reads this to detect a stale address;
-- it never holds Keycloak administration access itself.
CREATE TABLE IF NOT EXISTS admin.identity_personal_client (
    provider text PRIMARY KEY CHECK (provider IN ('claude', 'openai', 'direct')),
    client_id text NOT NULL,
    origin text NOT NULL,
    provisioned_at timestamptz NOT NULL DEFAULT now()
);
-- migrate:down
-- Forward-only: provisioning evidence is retained on downgrade.
