-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

-- Intermediate products now belong only to the currently executing runner.
DROP TABLE IF EXISTS indexing.pipeline_chunks;
DROP TABLE IF EXISTS indexing.workflow_producers;

-- migrate:down
-- Removed intermediate work is intentionally not recoverable in development.
