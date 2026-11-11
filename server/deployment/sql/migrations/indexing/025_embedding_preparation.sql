-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE indexing.documents ADD COLUMN preparation_id text;
COMMENT ON COLUMN indexing.documents.preparation_id IS
    'Document preparation snapshot of the last completed generation; excludes query-only instructions.';

-- migrate:down
ALTER TABLE indexing.documents DROP COLUMN preparation_id;
