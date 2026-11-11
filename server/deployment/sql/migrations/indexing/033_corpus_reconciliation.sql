-- migrate:up
ALTER TABLE indexing.embedding_rebuild_jobs ADD COLUMN scan_job_id uuid REFERENCES indexing.bulk_index_jobs(id);
ALTER TABLE indexing.bulk_index_jobs ADD COLUMN phase text NOT NULL DEFAULT 'scanning';
ALTER TABLE indexing.bulk_index_jobs ADD COLUMN new_count bigint NOT NULL DEFAULT 0;
UPDATE indexing.bulk_index_jobs SET phase='indexing' WHERE status IN ('running','completed');
-- Old discovery could already have queued work before traversal completed.
-- Fence those deliveries; Resume creates a fresh run using the new inventory.
UPDATE indexing.bulk_index_jobs SET status='failed',scan_id=NULL,completed_at=now(),
    error_message='Scan workflow upgraded. Resume this job to start a fresh scan and reconciliation.'
    WHERE status IN ('queued','preparing');
CREATE TABLE indexing.corpus_scan_runs (
    scan_id uuid PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES indexing.bulk_index_jobs(id) ON DELETE CASCADE,
    roots jsonb NOT NULL,
    identities jsonb NOT NULL,
    phase text NOT NULL DEFAULT 'scanning',
    cursor jsonb,
    discovered bigint NOT NULL DEFAULT 0,
    reconciled bigint NOT NULL DEFAULT 0,
    published bigint NOT NULL DEFAULT 0,
    delete_cursor text NOT NULL DEFAULT '',
    deleted bigint NOT NULL DEFAULT 0,
    new_files bigint NOT NULL DEFAULT 0
);
CREATE TABLE indexing.corpus_scan_files (
    scan_id uuid NOT NULL REFERENCES indexing.corpus_scan_runs(scan_id) ON DELETE CASCADE,
    file_path text NOT NULL,
    folder_id uuid REFERENCES crawl.folders(id),
    ordinal bigint NOT NULL,
    PRIMARY KEY(scan_id,file_path),
    UNIQUE(scan_id,ordinal)
);
-- Historical full jobs remain historical; unfinished full jobs must rediscover
-- their corpus before any staged replacement can be activated.
DELETE FROM indexing.index_documents WHERE index_id IN (
    SELECT index_id FROM indexing.embedding_rebuild_jobs WHERE operation='full' AND NOT activated);
DELETE FROM indexing.index_vectors WHERE index_id IN (
    SELECT index_id FROM indexing.embedding_rebuild_jobs WHERE operation='full' AND NOT activated);
DELETE FROM indexing.embedding_rebuild_items WHERE job_id IN (
    SELECT id FROM indexing.embedding_rebuild_jobs WHERE operation='full' AND NOT activated);
-- migrate:down
DROP TABLE indexing.corpus_scan_files;
DROP TABLE indexing.corpus_scan_runs;
ALTER TABLE indexing.bulk_index_jobs DROP COLUMN phase;
ALTER TABLE indexing.bulk_index_jobs DROP COLUMN new_count;
ALTER TABLE indexing.embedding_rebuild_jobs DROP COLUMN scan_job_id;
