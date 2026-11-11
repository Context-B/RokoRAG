-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE ai.embedding_profiles DROP COLUMN model_config_id;
DROP TABLE ai.model_configs;
CREATE TABLE ai.model_sources (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    provider text NOT NULL CHECK (provider IN ('openai', 'anthropic', 'local')),
    endpoint text NOT NULL,
    api_version text NOT NULL DEFAULT '',
    credential_id uuid,
    CHECK (provider = 'local' OR credential_id IS NOT NULL)
);
CREATE TABLE ai.model_deployments (
    id uuid PRIMARY KEY,
    source_id uuid NOT NULL REFERENCES ai.model_sources(id) ON DELETE RESTRICT,
    model_name text NOT NULL UNIQUE,
    provider_model_name text NOT NULL,
    is_active boolean NOT NULL DEFAULT true,
    revision bigint NOT NULL DEFAULT 1,
    sync_state text NOT NULL DEFAULT 'pending' CHECK (sync_state IN ('pending','applied','failed'))
);
-- migrate:down
DROP TABLE ai.model_deployments;
DROP TABLE ai.model_sources;
