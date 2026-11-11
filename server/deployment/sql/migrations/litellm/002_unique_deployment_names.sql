-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

-- On a fresh install Prisma creates this table later, using the same unique
-- index declared in the RokoRAG LiteLLM image's schema customization.
DO $$
BEGIN
    IF to_regclass('litellm."LiteLLM_ProxyModelTable"') IS NOT NULL THEN
        CREATE UNIQUE INDEX IF NOT EXISTS "LiteLLM_ProxyModelTable_model_name_key"
            ON litellm."LiteLLM_ProxyModelTable" (model_name);
    END IF;
END $$;

-- migrate:down
DROP INDEX IF EXISTS litellm."LiteLLM_ProxyModelTable_model_name_key";
