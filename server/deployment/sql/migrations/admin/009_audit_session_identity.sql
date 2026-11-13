-- migrate:up
ALTER TABLE admin.console_sessions ADD COLUMN audit_session_id uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE admin.console_sessions ADD COLUMN identity_issuer text NOT NULL DEFAULT '';
-- Existing sessions have no captured issuer. Require a fresh sign-in rather than guessing.
UPDATE admin.console_sessions SET expires_at = now() WHERE identity_issuer = '';
-- migrate:down
-- Forward-only: audit session IDs are not authentication credentials.
