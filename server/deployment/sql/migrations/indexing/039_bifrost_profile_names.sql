-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

-- Index migration 031 reads the old AI column during a fresh install.
-- Rename it here, after that migration has copied the original profiles.
ALTER TABLE ai.embedding_profiles
    DROP CONSTRAINT chk_embedding_profiles_route_type,
    DROP CONSTRAINT chk_embedding_profiles_cloud_route;

ALTER TABLE ai.embedding_profiles RENAME COLUMN litellm_model_id TO bifrost_model_id;
ALTER INDEX ai.idx_embedding_profiles_litellm_model_id RENAME TO idx_embedding_profiles_bifrost_model_id;

UPDATE ai.embedding_profiles
SET route_type = 'cloud_bifrost'
WHERE route_type = 'cloud_litellm';

UPDATE ai.embedding_profiles
SET profile_name = 'default-cloud-bifrost'
WHERE profile_name = 'default-cloud-litellm'
  AND NOT EXISTS (
      SELECT 1 FROM ai.embedding_profiles WHERE profile_name = 'default-cloud-bifrost'
  );

ALTER TABLE ai.embedding_profiles
    ADD CONSTRAINT chk_embedding_profiles_route_type
        CHECK (route_type IN ('local_fastembed', 'cloud_bifrost')),
    ADD CONSTRAINT chk_embedding_profiles_cloud_route
        CHECK (route_type <> 'cloud_bifrost' OR bifrost_model_id IS NOT NULL);

UPDATE indexing.index_versions
SET profile = jsonb_set(profile, '{route_type}', '"cloud_bifrost"')
WHERE profile->>'route_type' = 'cloud_litellm';

UPDATE indexing.embedding_rebuild_jobs
SET target_profile = jsonb_set(target_profile, '{route_type}', '"cloud_bifrost"')
WHERE target_profile->>'route_type' = 'cloud_litellm';

-- migrate:down
-- Forward-only. Previous application versions require a pre-upgrade database backup.
