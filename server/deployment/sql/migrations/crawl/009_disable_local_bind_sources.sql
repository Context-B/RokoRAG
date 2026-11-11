-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Host filesystem access belongs exclusively to the authenticated Native Agent.
-- Retain legacy rows for document history, but prevent them from supplying an
-- indexable scope after the deployment bind mounts are removed.
UPDATE crawl.folders AS folder
SET is_active = false,
    updated_at = now()
FROM crawl.storage_sources AS source
WHERE folder.source_id = source.id
  AND source.source_type = 'local_bind';

UPDATE crawl.storage_sources
SET is_active = false,
    health_status = 'unavailable',
    health_message = 'Direct host bind mounts are no longer supported.',
    updated_at = now()
WHERE source_type = 'local_bind';

-- migrate:down

-- Deliberately do not restore host filesystem access during rollback.
