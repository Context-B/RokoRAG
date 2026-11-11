-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- LiteLLM owns its tables through its database-backed proxy migrations.

CREATE SCHEMA IF NOT EXISTS litellm;

-- migrate:down

-- Baseline migrations are forward-only for now.
