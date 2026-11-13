-- migrate:up
-- Attribution is job metadata, not an audit delivery queue.
-- Existing jobs deliberately retain NULL (initiator unavailable).
ALTER TABLE indexing.bulk_index_jobs ADD COLUMN audit_context jsonb;
ALTER TABLE indexing.embedding_rebuild_jobs ADD COLUMN audit_context jsonb;

-- migrate:down
-- Forward-only: retain job initiator attribution during rollback.
