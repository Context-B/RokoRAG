-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Short-lived OIDC handshakes and opaque server-side Console sessions. Raw
-- browser tokens are never persisted; only SHA-256 hashes are stored.

CREATE TABLE admin.oidc_login_transactions (
    transaction_hash text PRIMARY KEY CHECK (transaction_hash ~ '^[0-9a-f]{64}$'),
    state_hash text NOT NULL UNIQUE CHECK (state_hash ~ '^[0-9a-f]{64}$'),
    nonce text NOT NULL,
    pkce_verifier text NOT NULL,
    return_to text NOT NULL DEFAULT '/',
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (return_to LIKE '/%' AND return_to NOT LIKE '//%')
);

CREATE TABLE admin.console_sessions (
    session_hash text PRIMARY KEY CHECK (session_hash ~ '^[0-9a-f]{64}$'),
    subject text NOT NULL,
    username text NOT NULL,
    email text,
    roles text[] NOT NULL DEFAULT '{}',
    csrf_hash text NOT NULL CHECK (csrf_hash ~ '^[0-9a-f]{64}$'),
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX console_sessions_expires_at_idx
    ON admin.console_sessions (expires_at);

-- migrate:down

-- Forward-only migration. Authentication state must not be dropped implicitly.
