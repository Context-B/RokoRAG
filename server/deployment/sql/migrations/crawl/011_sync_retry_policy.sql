-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

ALTER TABLE crawl.folders
 ADD COLUMN sync_retry_policy text NOT NULL DEFAULT 'every' CHECK(sync_retry_policy IN ('every','cooldown','manual')),
 ADD COLUMN sync_retry_hours integer NOT NULL DEFAULT 24 CHECK(sync_retry_hours BETWEEN 1 AND 8760);
-- migrate:down
ALTER TABLE crawl.folders DROP COLUMN sync_retry_policy, DROP COLUMN sync_retry_hours;
