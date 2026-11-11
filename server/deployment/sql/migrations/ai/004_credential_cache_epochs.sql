-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

CREATE TABLE ai.credential_cache_epochs (
    credential_id uuid NOT NULL,
    endpoint text NOT NULL,
    revision bigint NOT NULL DEFAULT 1,
    updating boolean NOT NULL DEFAULT false,
    PRIMARY KEY (credential_id, endpoint)
);
-- migrate:down
DROP TABLE ai.credential_cache_epochs;
