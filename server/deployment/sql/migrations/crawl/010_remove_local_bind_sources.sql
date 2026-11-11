-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

DELETE FROM crawl.folders AS folder
USING crawl.storage_sources AS source
WHERE folder.source_id = source.id AND source.source_type = 'local_bind';

DELETE FROM crawl.storage_sources WHERE source_type = 'local_bind';

-- migrate:down
-- Retired source configuration is not recreated on rollback.
