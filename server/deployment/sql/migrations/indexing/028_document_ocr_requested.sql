-- migrate:up
-- SPDX-License-Identifier: GPL-3.0-only
-- Copyright (c) 2026 Context B LLC

-- NULL means the OCR choice used for the indexed generation is unknown.
ALTER TABLE indexing.documents ADD COLUMN ocr_requested boolean;

-- migrate:down
ALTER TABLE indexing.documents DROP COLUMN ocr_requested;
