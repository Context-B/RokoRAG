-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE crawl.storage_sources DROP CONSTRAINT ck_storage_sources_type;
ALTER TABLE crawl.storage_sources ADD CONSTRAINT ck_storage_sources_type
    CHECK (source_type IN ('local_bind', 'smb', 'nfs', 'native_agent'));

-- migrate:down
-- Native references must be removed explicitly before reverting the schema.
ALTER TABLE crawl.storage_sources DROP CONSTRAINT ck_storage_sources_type;
ALTER TABLE crawl.storage_sources ADD CONSTRAINT ck_storage_sources_type
    CHECK (source_type IN ('local_bind', 'smb', 'nfs'));
