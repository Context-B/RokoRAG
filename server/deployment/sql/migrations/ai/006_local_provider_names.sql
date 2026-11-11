-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE ai.model_sources ADD COLUMN local_name text;
UPDATE ai.model_sources SET local_name='Local provider ' || id::text WHERE provider='local';
ALTER TABLE ai.model_sources ADD CONSTRAINT model_sources_local_name_check CHECK (
    (provider='local' AND local_name IS NOT NULL AND local_name=btrim(local_name)
        AND char_length(local_name) BETWEEN 1 AND 120)
    OR (provider<>'local' AND local_name IS NULL));
CREATE UNIQUE INDEX model_sources_local_name_key ON ai.model_sources (lower(local_name))
    WHERE provider='local';

-- migrate:down
ALTER TABLE ai.model_sources DROP COLUMN local_name;
