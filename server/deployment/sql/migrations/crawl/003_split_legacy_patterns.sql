-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC


-- Earlier development configuration stored semicolon-separated patterns in one
-- row. Typed folder rules require one glob per row.

WITH legacy AS (
    SELECT id, folder_id, pattern_type, enabled,
           btrim(value) AS pattern
    FROM crawl.file_patterns
    CROSS JOIN LATERAL regexp_split_to_table(pattern, '\s*;\s*') AS value
    WHERE position(';' IN pattern) > 0
), inserted AS (
    INSERT INTO crawl.file_patterns (folder_id, pattern_type, pattern, enabled)
    SELECT folder_id, pattern_type, pattern, enabled
    FROM legacy
    WHERE pattern <> ''
    ON CONFLICT (folder_id, pattern_type, pattern) DO UPDATE
    SET enabled = EXCLUDED.enabled, updated_at = now()
)
DELETE FROM crawl.file_patterns
WHERE id IN (SELECT id FROM legacy);

-- migrate:down

-- Splitting legacy values is intentionally not reversed.
