-- migrate:up
-- Setup holds the wizard row lock through verification. Publish stages separately
-- so another request can read them while the test is still running.
CREATE TABLE indexing.first_index_probe_progress (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    attempt uuid NOT NULL,
    stage text NOT NULL
);

-- migrate:down
DROP TABLE indexing.first_index_probe_progress;
