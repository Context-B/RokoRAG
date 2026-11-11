-- migrate:up
ALTER TABLE ai.chat_clients DROP CONSTRAINT chat_clients_provider_check;
ALTER TABLE ai.chat_clients ADD CONSTRAINT chat_clients_provider_check CHECK (
 (provider='openai' AND (
   (tunnel_id ~ '^tunnel_[A-Za-z0-9_-]+$' AND credential_endpoint IN ('https://api.openai.com','https://api.openai.com/v1') AND public_origin='')
   OR (tunnel_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' AND credential_endpoint='https://api.cloudflare.com' AND (public_origin='' OR public_origin ~ '^https://[^/]+$'))))
 OR (provider='claude' AND tunnel_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
   AND credential_endpoint='https://api.cloudflare.com' AND (public_origin='' OR public_origin ~ '^https://[^/]+$'))
);

-- migrate:down
DO $$ BEGIN
 IF EXISTS (SELECT 1 FROM ai.chat_clients WHERE provider='openai' AND credential_endpoint='https://api.cloudflare.com') THEN
   RAISE EXCEPTION 'Remove ChatGPT Cloudflare connections before reverting this migration';
 END IF;
END $$;
ALTER TABLE ai.chat_clients DROP CONSTRAINT chat_clients_provider_check;
ALTER TABLE ai.chat_clients ADD CONSTRAINT chat_clients_provider_check CHECK (
 (provider='openai' AND tunnel_id ~ '^tunnel_[A-Za-z0-9_-]+$'
  AND credential_endpoint IN ('https://api.openai.com','https://api.openai.com/v1') AND public_origin='')
 OR (provider='claude' AND tunnel_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
  AND credential_endpoint='https://api.cloudflare.com'
  AND (public_origin='' OR public_origin ~ '^https://[^/]+$'))
);
