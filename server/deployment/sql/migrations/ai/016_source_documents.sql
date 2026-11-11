-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC
CREATE TABLE ai.source_document_settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    enabled boolean NOT NULL DEFAULT true,
    origin text NOT NULL DEFAULT ''
);
INSERT INTO ai.source_document_settings(singleton) VALUES (true);
-- migrate:down
-- Forward-only: preserve administrator configuration.
