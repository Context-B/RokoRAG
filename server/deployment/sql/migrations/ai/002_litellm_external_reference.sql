-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- LiteLLM owns model deployment metadata. RokoRAG stores only the external
-- deployment identifier selected by an embedding profile.

ALTER TABLE ai.embedding_profiles
    ADD COLUMN IF NOT EXISTS litellm_model_id text;

UPDATE ai.embedding_profiles AS profile
SET litellm_model_id = model.model_info ->> 'id'
FROM ai.litellm_model_configs AS model
WHERE profile.litellm_model_config_id = model.id
  AND profile.litellm_model_id IS NULL;

ALTER TABLE ai.embedding_profiles
    DROP CONSTRAINT IF EXISTS chk_embedding_profiles_cloud_route;

ALTER TABLE ai.embedding_profiles
    ADD CONSTRAINT chk_embedding_profiles_cloud_route
        CHECK (route_type <> 'cloud_litellm' OR litellm_model_id IS NOT NULL);

ALTER TABLE ai.embedding_profiles
    DROP COLUMN IF EXISTS litellm_model_config_id;

DROP TABLE IF EXISTS ai.litellm_model_configs;

CREATE INDEX IF NOT EXISTS idx_embedding_profiles_litellm_model_id
    ON ai.embedding_profiles(litellm_model_id)
    WHERE litellm_model_id IS NOT NULL;

-- migrate:down

-- Forward-only migration. LiteLLM remains the source of truth for deployments.
