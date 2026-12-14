-- migrate:up
-- File deliveries and replacement workers share the first resolved configuration
-- for a run. Resuming a cancelled job starts a new numbered run.
CREATE TABLE indexing.run_embedding_settings (
    job_id uuid NOT NULL REFERENCES indexing.bulk_index_jobs(id) ON DELETE CASCADE,
    run_number integer NOT NULL,
    snapshot jsonb NOT NULL,
    PRIMARY KEY (job_id, run_number)
);

-- migrate:down
DROP TABLE indexing.run_embedding_settings;
