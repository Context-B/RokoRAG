-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE ai.model_sources DROP COLUMN name;

-- migrate:down
ALTER TABLE ai.model_sources ADD COLUMN name text;
UPDATE ai.model_sources SET name=id::text;
ALTER TABLE ai.model_sources ALTER COLUMN name SET NOT NULL;
ALTER TABLE ai.model_sources ADD UNIQUE (name);
