-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE indexing.bulk_index_jobs ADD COLUMN folder_id uuid REFERENCES crawl.folders(id) ON DELETE SET NULL;
WITH scoped AS (
 SELECT j.id, (array_agg((f->>'folder_id')::uuid))[1] AS folder_id
 FROM indexing.bulk_index_jobs j, jsonb_array_elements(j.folder_scopes) f
 WHERE f->>'folder_id' IS NOT NULL AND COALESCE((f->>'is_active')::boolean,true)
 GROUP BY j.id HAVING count(*)=1
)
UPDATE indexing.bulk_index_jobs j SET folder_id=s.folder_id FROM scoped s
WHERE j.id=s.id AND EXISTS(SELECT 1 FROM crawl.folders f WHERE f.id=s.folder_id);
-- Keep only the newest active request when older development runs overlap.
WITH ranked AS (
 SELECT id,row_number() OVER(PARTITION BY folder_id ORDER BY created_at DESC,id DESC) AS n
 FROM indexing.bulk_index_jobs WHERE folder_id IS NOT NULL
 AND status IN ('queued','preparing','running','cancel_requested')
)
UPDATE indexing.bulk_index_jobs SET status='cancelled',completed_at=now(),updated_at=now()
WHERE id IN (SELECT id FROM ranked WHERE n>1);
CREATE INDEX bulk_jobs_folder_latest ON indexing.bulk_index_jobs(folder_id,created_at DESC,id DESC);
CREATE UNIQUE INDEX bulk_jobs_folder_active ON indexing.bulk_index_jobs(folder_id)
WHERE folder_id IS NOT NULL AND status IN ('queued','preparing','running','cancel_requested');
-- migrate:down
DROP INDEX indexing.bulk_jobs_folder_active;
DROP INDEX indexing.bulk_jobs_folder_latest;
ALTER TABLE indexing.bulk_index_jobs DROP COLUMN folder_id;
