-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

DO $$ BEGIN
 IF EXISTS (SELECT provider FROM ai.chat_clients GROUP BY provider HAVING count(*) > 1) THEN
  RAISE EXCEPTION 'Keep only one ChatGPT and one Claude connection in Chat clients before retrying this migration. Existing connections have not been deleted.';
 END IF;
END $$;
CREATE UNIQUE INDEX chat_clients_provider_singleton ON ai.chat_clients(provider);

-- migrate:down
DROP INDEX ai.chat_clients_provider_singleton;
