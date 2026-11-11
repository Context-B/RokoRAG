-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Keycloak owns its tables and migrations within this dedicated schema.
CREATE SCHEMA IF NOT EXISTS keycloak;

-- migrate:down

-- Identity migrations are forward-only; never drop Keycloak state implicitly.
