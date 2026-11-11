-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Each watched folder owns a complete, independent include/exclude rule set.

ALTER TABLE crawl.file_patterns
    ADD COLUMN IF NOT EXISTS pattern_type text NOT NULL DEFAULT 'include';

ALTER TABLE crawl.file_patterns
    DROP CONSTRAINT IF EXISTS file_patterns_pattern_type_check;
ALTER TABLE crawl.file_patterns
    ADD CONSTRAINT file_patterns_pattern_type_check
    CHECK (pattern_type IN ('include', 'exclude'));

ALTER TABLE crawl.file_patterns
    DROP CONSTRAINT IF EXISTS file_patterns_folder_id_pattern_key;
ALTER TABLE crawl.file_patterns
    ADD CONSTRAINT file_patterns_folder_id_pattern_type_pattern_key
    UNIQUE (folder_id, pattern_type, pattern);

CREATE INDEX IF NOT EXISTS idx_file_patterns_folder_type
    ON crawl.file_patterns(folder_id, pattern_type)
    WHERE enabled;

-- migrate:down

DROP INDEX IF EXISTS crawl.idx_file_patterns_folder_type;
ALTER TABLE crawl.file_patterns
    DROP CONSTRAINT IF EXISTS file_patterns_folder_id_pattern_type_pattern_key;
DELETE FROM crawl.file_patterns WHERE pattern_type = 'exclude';
ALTER TABLE crawl.file_patterns
    ADD CONSTRAINT file_patterns_folder_id_pattern_key
    UNIQUE (folder_id, pattern);
ALTER TABLE crawl.file_patterns
    DROP COLUMN IF EXISTS pattern_type;
