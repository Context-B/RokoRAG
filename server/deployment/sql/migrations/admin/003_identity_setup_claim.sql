-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- The first browser to begin setup atomically claims the uninitialized
-- installation. Only a hash is persisted; the opaque value remains in an
-- HttpOnly browser cookie and expires if setup is abandoned.

CREATE TABLE admin.identity_setup_claim (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    token_hash text NOT NULL CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE admin.identity_setup_claim IS
    'Expiring first-browser claim for an otherwise uninitialized installation.';

-- migrate:down

-- Forward-only migration. Setup security state must not be dropped implicitly.
