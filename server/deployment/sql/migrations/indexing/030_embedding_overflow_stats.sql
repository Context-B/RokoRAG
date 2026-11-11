-- migrate:up
CREATE TABLE indexing.embedding_overflow_stats (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    epoch bigint NOT NULL DEFAULT 0,
    attempted bigint NOT NULL DEFAULT 0 CHECK (attempted >= 0),
    oversized bigint NOT NULL DEFAULT 0 CHECK (oversized >= 0 AND oversized <= attempted),
    reset_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO indexing.embedding_overflow_stats (singleton) VALUES (true);

-- migrate:down
DROP TABLE indexing.embedding_overflow_stats;
