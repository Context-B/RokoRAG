-- migrate:up
ALTER TABLE indexing.document_listing_cursors
    ADD COLUMN extensions text[] NOT NULL DEFAULT '{}';

CREATE INDEX documents_extension_id_idx ON indexing.documents
    (lower(substring(file_name from '^.+[.]([^.]+)$')), id);

-- migrate:down
DROP INDEX indexing.documents_extension_id_idx;
ALTER TABLE indexing.document_listing_cursors DROP COLUMN extensions;
