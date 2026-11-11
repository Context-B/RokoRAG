-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Model, parser, LiteLLM mirror, and embedding route configuration.

CREATE SCHEMA IF NOT EXISTS ai;

CREATE TABLE IF NOT EXISTS ai.model_configs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    config_name text NOT NULL UNIQUE,
    model_role text NOT NULL DEFAULT 'embedding',
    provider text NOT NULL,
    model_name text NOT NULL,
    model_url text,
    vector_dimensions integer,
    params jsonb NOT NULL DEFAULT '{}'::jsonb,
    auth_key_encrypted text,
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chk_model_configs_model_role
        CHECK (model_role IN ('embedding', 'parsing', 'vision'))
);

CREATE INDEX IF NOT EXISTS idx_model_configs_is_active ON ai.model_configs(is_active);
CREATE INDEX IF NOT EXISTS idx_model_configs_model_role ON ai.model_configs(model_role);

CREATE TABLE IF NOT EXISTS ai.litellm_model_configs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    model_name text NOT NULL UNIQUE,
    provider text NOT NULL,
    provider_model_name text NOT NULL,
    api_base_url text,
    auth_key_encrypted text,
    litellm_params jsonb NOT NULL DEFAULT '{}'::jsonb,
    model_info jsonb NOT NULL DEFAULT '{}'::jsonb,
    is_active boolean NOT NULL DEFAULT true,
    synced_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_litellm_model_configs_is_active ON ai.litellm_model_configs(is_active);

CREATE TABLE IF NOT EXISTS ai.embedding_profiles (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    profile_name text NOT NULL UNIQUE,
    route_type text NOT NULL,
    model_config_id uuid REFERENCES ai.model_configs(id) ON DELETE SET NULL,
    litellm_model_config_id uuid REFERENCES ai.litellm_model_configs(id) ON DELETE SET NULL,
    fastembed_model_name text,
    vector_dimensions integer NOT NULL,
    is_default boolean NOT NULL DEFAULT false,
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chk_embedding_profiles_route_type
        CHECK (route_type IN ('local_fastembed', 'cloud_litellm')),
    CONSTRAINT chk_embedding_profiles_local_route
        CHECK (route_type <> 'local_fastembed' OR fastembed_model_name IS NOT NULL),
    CONSTRAINT chk_embedding_profiles_cloud_route
        CHECK (route_type <> 'cloud_litellm' OR litellm_model_config_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_embedding_profiles_is_active ON ai.embedding_profiles(is_active);
CREATE UNIQUE INDEX IF NOT EXISTS idx_embedding_profiles_single_default
    ON ai.embedding_profiles(is_default)
    WHERE is_default;

CREATE TABLE IF NOT EXISTS ai.parser_configs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    parser_name text NOT NULL UNIQUE,
    provider text NOT NULL,
    model_name text,
    model_url text,
    auth_key_encrypted text,
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_parser_configs_is_active ON ai.parser_configs(is_active);

-- migrate:down

-- Baseline migrations are forward-only for now.
