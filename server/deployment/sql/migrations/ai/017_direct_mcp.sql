-- migrate:up
CREATE TABLE ai.direct_mcp (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    enabled boolean NOT NULL DEFAULT false,
    clients jsonb NOT NULL DEFAULT '[]',
    revision bigint NOT NULL DEFAULT 1,
    runtime_revision bigint,
    runtime_heartbeat timestamptz,
    runtime_message text NOT NULL DEFAULT ''
);
INSERT INTO ai.direct_mcp(singleton) VALUES (true);
-- migrate:down
-- Preserve administrator configuration.
