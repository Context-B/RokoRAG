-- migrate:up
ALTER TABLE indexing.document_listing_cursors ADD COLUMN collection_ids uuid[] NOT NULL DEFAULT '{}';
CREATE TABLE indexing.collection_listing_cursors (
    token_hash text PRIMARY KEY,
    last_collection_id uuid NOT NULL,
    name_contains text NOT NULL,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '1 hour'
);
CREATE INDEX collection_listing_cursors_expiry_idx ON indexing.collection_listing_cursors(expires_at);

-- migrate:down
DROP TABLE indexing.collection_listing_cursors;
ALTER TABLE indexing.document_listing_cursors DROP COLUMN collection_ids;
