-- migrate:up
CREATE TABLE ai.local_claude_setup (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    installation_id uuid NOT NULL,
    name text NOT NULL,
    revision bigint NOT NULL,
    endpoint text NOT NULL,
    attempt uuid NOT NULL,
    phase integer NOT NULL DEFAULT 1,
    events jsonb NOT NULL DEFAULT '{}',
    subject text,
    complete boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now()
);
-- migrate:down
-- Preserve setup history.
