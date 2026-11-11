-- migrate:up
CREATE TABLE ai.chat_setup (
 client_id uuid PRIMARY KEY REFERENCES ai.chat_clients(id) ON DELETE CASCADE,
 revision bigint NOT NULL,
 attempt uuid NOT NULL,
 phase text NOT NULL DEFAULT 'connection',
 status text NOT NULL DEFAULT 'pending',
 checks jsonb NOT NULL DEFAULT '[]',
 events jsonb NOT NULL DEFAULT '{}',
 challenge uuid NOT NULL,
 oauth_client text,
 token_hash text,
 document_hash text,
 updated_at timestamptz NOT NULL DEFAULT now()
);
-- migrate:down
DROP TABLE ai.chat_setup;
