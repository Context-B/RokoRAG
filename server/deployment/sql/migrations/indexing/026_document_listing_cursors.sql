-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

CREATE TABLE indexing.document_listing_cursors (
    token_hash text PRIMARY KEY,
    last_document_id uuid NOT NULL,
    name_contains text NOT NULL,
    path_prefix text NOT NULL,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '1 hour'
);
CREATE INDEX document_listing_cursors_expiry ON indexing.document_listing_cursors(expires_at);

-- migrate:down
DROP TABLE indexing.document_listing_cursors;
