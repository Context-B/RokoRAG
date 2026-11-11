-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

CREATE TABLE ai.chat_clients (
 id uuid PRIMARY KEY,
 name text NOT NULL CHECK(length(btrim(name)) BETWEEN 1 AND 120),
 tunnel_id text NOT NULL UNIQUE CHECK(tunnel_id ~ '^tunnel_[A-Za-z0-9_-]+$'),
 credential_id uuid NOT NULL,
 credential_endpoint text NOT NULL CHECK(credential_endpoint IN ('https://api.openai.com','https://api.openai.com/v1')),
 enabled boolean NOT NULL DEFAULT false,
 revision bigint NOT NULL DEFAULT 1,
 test_requested bigint NOT NULL DEFAULT 0,
 test_completed bigint NOT NULL DEFAULT 0,
 test_result text NOT NULL DEFAULT 'Not tested',
 state text NOT NULL DEFAULT 'disabled',
 message text NOT NULL DEFAULT '',
 heartbeat timestamptz,
 chatgpt_verified_at timestamptz
);
CREATE UNIQUE INDEX chat_clients_name_key ON ai.chat_clients(lower(name));
-- migrate:down
DROP TABLE ai.chat_clients;
