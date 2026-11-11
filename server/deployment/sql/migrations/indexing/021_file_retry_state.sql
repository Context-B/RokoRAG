-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE indexing.bulk_index_jobs ADD COLUMN retry_incomplete boolean NOT NULL DEFAULT false;
CREATE TABLE indexing.file_retry_state (
 file_path text PRIMARY KEY,
 message_id uuid,
 failed_at timestamptz NOT NULL DEFAULT now(),
 source_modified_ns bigint,
 source_size_bytes bigint
);
-- Recover the known fingerprint of existing partial attempts; unknown fingerprints
-- remain eligible so changed files are never suppressed without evidence.
INSERT INTO indexing.file_retry_state(file_path,failed_at,source_modified_ns,source_size_bytes)
SELECT file_path,COALESCE(processed_at,updated_at),source_modified_ns,file_size
FROM indexing.documents WHERE status IN ('partial','embedding_pending');
-- Earlier failures may predate document creation. Their fingerprint is unknown,
-- so retry once to observe it rather than guessing that the file is unchanged.
INSERT INTO indexing.file_retry_state(file_path,message_id,failed_at)
SELECT r.file_path,r.message_id,r.completed_at
FROM (SELECT DISTINCT ON(file_path) * FROM indexing.file_task_results
      ORDER BY file_path,completed_at DESC,message_id DESC) r
LEFT JOIN indexing.documents d ON d.file_path=r.file_path
WHERE r.result->>'status'='failed'
  AND (d.processed_at IS NULL OR d.processed_at<=r.completed_at)
ON CONFLICT(file_path) DO NOTHING;
-- migrate:down
DROP TABLE indexing.file_retry_state;
ALTER TABLE indexing.bulk_index_jobs DROP COLUMN retry_incomplete;
