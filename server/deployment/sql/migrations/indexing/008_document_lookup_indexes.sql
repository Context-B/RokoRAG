-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Console index-checker lookups support exact and case-insensitive filename and
-- canonical-path matching without scanning the document catalog.

CREATE INDEX IF NOT EXISTS idx_documents_file_name
    ON indexing.documents(file_name);
CREATE INDEX IF NOT EXISTS idx_documents_file_name_lower
    ON indexing.documents(lower(file_name));
CREATE INDEX IF NOT EXISTS idx_documents_file_path_lower
    ON indexing.documents(lower(file_path));

-- migrate:down

DROP INDEX IF EXISTS indexing.idx_documents_file_path_lower;
DROP INDEX IF EXISTS indexing.idx_documents_file_name_lower;
DROP INDEX IF EXISTS indexing.idx_documents_file_name;
