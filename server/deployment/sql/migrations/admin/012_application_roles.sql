-- migrate:up
-- Existing sessions must sign in again to obtain verifiable access credentials.
DELETE FROM admin.console_sessions;
ALTER TABLE admin.console_sessions
    ADD COLUMN refresh_token text NOT NULL,
    ADD COLUMN authorization_expires_at timestamptz NOT NULL;

-- Explicitly select the initial administrator for the new three-role model.
UPDATE admin.identity_bootstrap SET initial_identity_subject = NULL,
    identity_admin_granted_at = NULL, identity_admin_auto_assign = false;

-- migrate:down
-- Forward-only: never resurrect sessions with stale authorization.
