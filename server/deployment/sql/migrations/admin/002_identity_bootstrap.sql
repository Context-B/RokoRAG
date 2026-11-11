-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Durable state for the one-time identity setup workflow. Keycloak remains the
-- user and credential store; this table contains only non-secret setup metadata.

CREATE TABLE admin.identity_bootstrap (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    status text NOT NULL CHECK (
        status IN ('configuring', 'awaiting_login_verification', 'complete', 'failed')
    ),
    identity_mode text NOT NULL CHECK (
        identity_mode IN ('local', 'enterprise_oidc', 'no_auth')
    ),
    issuer_url text,
    provider_alias text,
    administrator_claim text,
    administrator_claim_value text,
    config_version integer NOT NULL DEFAULT 1 CHECK (config_version > 0),
    last_error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    CHECK (
        identity_mode <> 'enterprise_oidc'
        OR (
            issuer_url IS NOT NULL
            AND provider_alias IS NOT NULL
            AND administrator_claim IS NOT NULL
            AND administrator_claim_value IS NOT NULL
        )
    ),
    CHECK (
        (status = 'complete' AND completed_at IS NOT NULL)
        OR (status <> 'complete' AND completed_at IS NULL)
    )
);

COMMENT ON TABLE admin.identity_bootstrap IS
    'One-row, non-secret state for first-install identity configuration.';

COMMENT ON COLUMN admin.identity_bootstrap.last_error IS
    'Sanitized retry information; credentials and tokens must never be stored here.';

-- migrate:down

-- Forward-only migration. Identity bootstrap state must not be dropped implicitly.
