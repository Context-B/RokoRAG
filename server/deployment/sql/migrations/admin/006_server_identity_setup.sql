-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

-- Initial account creation now runs during server setup, not through a browser claim.
DROP TABLE IF EXISTS admin.identity_setup_keys;
DROP TABLE IF EXISTS admin.identity_setup_claim;
UPDATE admin.identity_bootstrap
SET last_error = 'Run server setup to create the administrator account.'
WHERE identity_mode = 'no_auth';

-- migrate:down
-- Forward-only. Do not restore the retired browser bootstrap mechanism.
