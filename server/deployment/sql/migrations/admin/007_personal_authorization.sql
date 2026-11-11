-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

-- Browser-bound Personal login transactions. Tokens are stored only as hashes;
-- pending Native requests and PKCE material remain on the protected server.
CREATE TABLE IF NOT EXISTS admin.personal_login_transactions (
    transaction_hash text PRIMARY KEY,
    state_hash text NOT NULL,
    client_id text NOT NULL,
    issuer text NOT NULL,
    callback_uri text NOT NULL,
    nonce text NOT NULL,
    pkce_verifier text NOT NULL,
    purpose text NOT NULL CHECK (purpose IN ('connector', 'document')),
    provider text NOT NULL CHECK (provider IN ('claude', 'openai', 'direct')),
    pending text NOT NULL,
    return_to text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);

-- migrate:down
-- Forward-only migration. Authentication state must not be dropped implicitly.
