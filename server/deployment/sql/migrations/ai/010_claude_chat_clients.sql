-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE ai.chat_clients ADD COLUMN provider text NOT NULL DEFAULT 'openai';
ALTER TABLE ai.chat_clients ADD COLUMN public_origin text NOT NULL DEFAULT '';
ALTER TABLE ai.chat_clients DROP CONSTRAINT chat_clients_tunnel_id_check;
ALTER TABLE ai.chat_clients DROP CONSTRAINT chat_clients_credential_endpoint_check;
ALTER TABLE ai.chat_clients ADD CONSTRAINT chat_clients_provider_check CHECK (
 (provider='openai' AND tunnel_id ~ '^tunnel_[A-Za-z0-9_-]+$'
  AND credential_endpoint IN ('https://api.openai.com','https://api.openai.com/v1') AND public_origin='')
 OR
 (provider='claude' AND tunnel_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
  AND credential_endpoint='https://api.cloudflare.com' AND public_origin ~ '^https://[^/]+$')
);
CREATE UNIQUE INDEX chat_clients_claude_singleton ON ai.chat_clients(provider) WHERE provider='claude';

-- migrate:down
-- Refuse rollback with a Claude connection rather than silently deleting configuration.
DO $$ BEGIN
 IF EXISTS (SELECT 1 FROM ai.chat_clients WHERE provider='claude') THEN
  RAISE EXCEPTION 'Remove Claude connections before reverting this migration';
 END IF;
END $$;
DROP INDEX ai.chat_clients_claude_singleton;
ALTER TABLE ai.chat_clients DROP CONSTRAINT chat_clients_provider_check;
ALTER TABLE ai.chat_clients DROP COLUMN provider;
ALTER TABLE ai.chat_clients DROP COLUMN public_origin;
ALTER TABLE ai.chat_clients ADD CONSTRAINT chat_clients_tunnel_id_check CHECK(tunnel_id ~ '^tunnel_[A-Za-z0-9_-]+$');
ALTER TABLE ai.chat_clients ADD CONSTRAINT chat_clients_credential_endpoint_check CHECK(credential_endpoint IN ('https://api.openai.com','https://api.openai.com/v1'));
