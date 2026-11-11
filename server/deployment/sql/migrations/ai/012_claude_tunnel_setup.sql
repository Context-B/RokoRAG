-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE ai.chat_clients DROP CONSTRAINT chat_clients_provider_check;
ALTER TABLE ai.chat_clients ADD CONSTRAINT chat_clients_provider_check CHECK (
 (provider='openai' AND tunnel_id ~ '^tunnel_[A-Za-z0-9_-]+$'
  AND credential_endpoint IN ('https://api.openai.com','https://api.openai.com/v1') AND public_origin='')
 OR
 (provider='claude' AND tunnel_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
  AND credential_endpoint='https://api.cloudflare.com'
  AND (public_origin='' OR public_origin ~ '^https://[^/]+$'))
);
ALTER TABLE ai.chat_clients ADD COLUMN runtime_revision bigint;
ALTER TABLE ai.chat_clients ADD COLUMN runtime_heartbeat timestamptz;
ALTER TABLE ai.chat_clients ADD COLUMN runtime_message text NOT NULL DEFAULT '';

-- migrate:down
-- Validation deliberately refuses rollback while unfinished tunnels exist.
ALTER TABLE ai.chat_clients DROP CONSTRAINT chat_clients_provider_check;
ALTER TABLE ai.chat_clients ADD CONSTRAINT chat_clients_provider_check CHECK (
 (provider='openai' AND tunnel_id ~ '^tunnel_[A-Za-z0-9_-]+$'
  AND credential_endpoint IN ('https://api.openai.com','https://api.openai.com/v1') AND public_origin='')
 OR
 (provider='claude' AND tunnel_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
  AND credential_endpoint='https://api.cloudflare.com' AND public_origin ~ '^https://[^/]+$')
);
ALTER TABLE ai.chat_clients DROP COLUMN runtime_revision;
ALTER TABLE ai.chat_clients DROP COLUMN runtime_heartbeat;
ALTER TABLE ai.chat_clients DROP COLUMN runtime_message;
