-- migrate:up
-- Legacy OpenAI tunnel rows cannot be converted to Cloudflare: they have no
-- Cloudflare UUID, token, or public address. Cascade removes their setup evidence.
DELETE FROM ai.chat_clients WHERE provider='openai' AND credential_endpoint<>'https://api.cloudflare.com';
ALTER TABLE ai.chat_clients DROP CONSTRAINT chat_clients_provider_check;
ALTER TABLE ai.chat_clients ADD CONSTRAINT chat_clients_provider_check CHECK (
 provider IN ('openai','claude')
 AND tunnel_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
 AND credential_endpoint='https://api.cloudflare.com'
 AND (public_origin='' OR public_origin ~ '^https://[^/]+$')
);

-- migrate:down
-- Deleted legacy connections cannot be recreated without their original settings.
ALTER TABLE ai.chat_clients DROP CONSTRAINT chat_clients_provider_check;
ALTER TABLE ai.chat_clients ADD CONSTRAINT chat_clients_provider_check CHECK (
 (provider='openai' AND (
   (tunnel_id ~ '^tunnel_[A-Za-z0-9_-]+$' AND credential_endpoint IN ('https://api.openai.com','https://api.openai.com/v1') AND public_origin='')
   OR (tunnel_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' AND credential_endpoint='https://api.cloudflare.com' AND (public_origin='' OR public_origin ~ '^https://[^/]+$'))))
 OR (provider='claude' AND tunnel_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
   AND credential_endpoint='https://api.cloudflare.com' AND (public_origin='' OR public_origin ~ '^https://[^/]+$'))
);
