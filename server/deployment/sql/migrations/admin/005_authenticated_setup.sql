-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

-- Upgrade requires authenticated setup without deleting installation data.
UPDATE admin.identity_bootstrap SET status = 'failed', completed_at = NULL,
    last_error = 'Sign-in is now required. Run the identity setup command on the server.',
    updated_at = now()
WHERE identity_mode = 'no_auth';

CREATE TABLE admin.identity_setup_keys (
    key_hash text PRIMARY KEY CHECK (key_hash ~ '^[0-9a-f]{64}$'),
    expires_at timestamptz NOT NULL
);

ALTER TABLE admin.oidc_login_transactions
    ADD COLUMN require_fresh boolean NOT NULL DEFAULT false,
    ADD COLUMN required_role text;

-- Invalidate existing sessions when the authentication policy changes.
DELETE FROM admin.console_sessions;
DELETE FROM admin.oidc_login_transactions;
DELETE FROM admin.identity_setup_claim;

-- migrate:down
-- Forward-only: do not restore unauthenticated access.
