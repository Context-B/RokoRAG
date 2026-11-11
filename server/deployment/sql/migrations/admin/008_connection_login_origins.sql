-- migrate:up
-- In-flight authorizations used the former deployment-wide issuer. New logins
-- bind their issuer and callback to the selected connection. Keep all grants.
DELETE FROM admin.personal_login_transactions;
DELETE FROM admin.oidc_login_transactions;

-- migrate:down
-- Forward-only authentication migration: consumed login transactions cannot be restored.
