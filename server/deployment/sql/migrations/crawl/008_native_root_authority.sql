-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- PostgreSQL owns the desired Native Agent root snapshot. Runtime access and
-- credentials remain in the Agent; these columns contain no credential bytes.
ALTER TABLE crawl.storage_sources
    ADD COLUMN IF NOT EXISTS native_source_type text,
    ADD COLUMN IF NOT EXISTS native_locator_kind text,
    ADD COLUMN IF NOT EXISTS desired_active boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS configuration_revision bigint NOT NULL DEFAULT 1;

ALTER TABLE crawl.storage_sources DROP CONSTRAINT ck_storage_sources_auth_mode;
ALTER TABLE crawl.storage_sources ADD CONSTRAINT ck_storage_sources_auth_mode
    CHECK (auth_mode IN ('none', 'password', 'kerberos', 'sec_sys', 'service_context'));

UPDATE crawl.storage_sources
SET native_source_type = CASE
        WHEN source_location LIKE '\\\\%' OR source_location LIKE '//%' THEN 'smb'
        ELSE 'local_ntfs'
    END,
    native_locator_kind = CASE
        WHEN source_location ~ '^[A-Za-z]:[\\/]' THEN 'local_path'
        ELSE 'unc_path'
    END,
    auth_mode = CASE WHEN auth_mode = 'none' THEN 'service_context' ELSE auth_mode END,
    desired_active = is_active
WHERE source_type = 'native_agent';

ALTER TABLE crawl.storage_sources ADD CONSTRAINT ck_native_storage_source_type
    CHECK (source_type <> 'native_agent' OR native_source_type IN ('local_ntfs', 'smb', 'mapped_drive'));
ALTER TABLE crawl.storage_sources ADD CONSTRAINT ck_native_storage_locator_kind
    CHECK (source_type <> 'native_agent' OR native_locator_kind IN ('local_path', 'unc_path', 'mapped_drive'));
ALTER TABLE crawl.storage_sources ADD CONSTRAINT ck_storage_source_configuration_revision
    CHECK (configuration_revision > 0);

CREATE TABLE crawl.native_storage_configuration (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    revision bigint NOT NULL CHECK (revision >= 0),
    legacy_import_complete boolean NOT NULL DEFAULT false
);
INSERT INTO crawl.native_storage_configuration (singleton, revision)
VALUES (true, 1)
ON CONFLICT (singleton) DO NOTHING;

CREATE UNIQUE INDEX uq_native_storage_source_location
    ON crawl.storage_sources (lower(source_location))
    WHERE source_type = 'native_agent' AND is_active;

-- migrate:down
DROP TABLE IF EXISTS crawl.native_storage_configuration;
DROP INDEX IF EXISTS crawl.uq_native_storage_source_location;
ALTER TABLE crawl.storage_sources DROP CONSTRAINT IF EXISTS ck_storage_source_configuration_revision;
ALTER TABLE crawl.storage_sources DROP CONSTRAINT IF EXISTS ck_native_storage_locator_kind;
ALTER TABLE crawl.storage_sources DROP CONSTRAINT IF EXISTS ck_native_storage_source_type;
ALTER TABLE crawl.storage_sources DROP CONSTRAINT ck_storage_sources_auth_mode;
ALTER TABLE crawl.storage_sources ADD CONSTRAINT ck_storage_sources_auth_mode
    CHECK (auth_mode IN ('none', 'password', 'kerberos', 'sec_sys'));
ALTER TABLE crawl.storage_sources
    DROP COLUMN IF EXISTS configuration_revision,
    DROP COLUMN IF EXISTS desired_active,
    DROP COLUMN IF EXISTS native_locator_kind,
    DROP COLUMN IF EXISTS native_source_type;
