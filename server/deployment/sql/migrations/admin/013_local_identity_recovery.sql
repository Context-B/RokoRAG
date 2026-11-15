-- migrate:up
-- Non-secret account identity for resuming a lost Keycloak create response.
ALTER TABLE admin.identity_bootstrap ADD COLUMN local_recovery_account jsonb;

-- migrate:down
-- Forward-only: retain interrupted recovery state.
