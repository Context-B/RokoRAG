-- migrate:up
-- Always retain the singleton so competing first-time saves lock the same row.
CREATE TABLE crawl.windows_export_configuration (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    source_id uuid REFERENCES crawl.storage_sources(id),
    relative_path text,
    windows_path text,
    directory_key text,
    policy jsonb NOT NULL DEFAULT '{}'
);
INSERT INTO crawl.windows_export_configuration DEFAULT VALUES;

-- migrate:down
DROP TABLE crawl.windows_export_configuration;
