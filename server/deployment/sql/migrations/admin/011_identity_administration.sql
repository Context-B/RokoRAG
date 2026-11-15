-- migrate:up
-- Non-secret, one-time grant state. Existing installations require explicit selection.
ALTER TABLE admin.identity_bootstrap
    ADD COLUMN initial_identity_subject text,
    ADD COLUMN identity_admin_granted_at timestamptz,
    ADD COLUMN identity_admin_auto_assign boolean NOT NULL DEFAULT false;

-- migrate:down
-- Forward-only: retain the grant record so a removed role is never restored by setup.
