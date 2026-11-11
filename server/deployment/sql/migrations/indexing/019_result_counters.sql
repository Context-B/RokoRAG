-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE indexing.bulk_index_jobs
 ADD COLUMN no_text_count bigint NOT NULL DEFAULT 0,
 ADD COLUMN skipped_count bigint NOT NULL DEFAULT 0;
-- Split historical combined counts where current-scan receipts are available.
WITH receipts AS (
 SELECT j.id,
 count(*) FILTER (WHERE r.result->>'reason'='no_text') AS no_text,
 count(*) FILTER (WHERE r.result->>'reason' IS DISTINCT FROM 'no_text') AS skipped
 FROM indexing.bulk_index_jobs j JOIN indexing.file_task_results r
 ON r.job_id=j.id AND r.scan_id=j.scan_id
 WHERE r.result->>'status'='skipped'
 GROUP BY j.id
), counts AS (
 SELECT j.id, least(j.unchanged_count,r.no_text) AS no_text,
 least(greatest(j.unchanged_count-r.no_text,0),r.skipped) AS skipped
 FROM indexing.bulk_index_jobs j JOIN receipts r ON r.id=j.id
)
UPDATE indexing.bulk_index_jobs j SET no_text_count=c.no_text, skipped_count=c.skipped,
 unchanged_count=j.unchanged_count-c.no_text-c.skipped FROM counts c WHERE c.id=j.id;
-- migrate:down
UPDATE indexing.bulk_index_jobs SET unchanged_count=unchanged_count+no_text_count+skipped_count;
ALTER TABLE indexing.bulk_index_jobs DROP COLUMN no_text_count, DROP COLUMN skipped_count;
