-- migrate:up
-- One wizard belongs to the installation, including when different administrators
-- configure the pipeline and folders. Never store provider credentials here.
CREATE TABLE indexing.first_index_setup (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    step text NOT NULL,
    revision bigint NOT NULL DEFAULT 0,
    choices jsonb NOT NULL DEFAULT '{}'
);
INSERT INTO indexing.first_index_setup (step)
SELECT CASE WHEN EXISTS (SELECT FROM crawl.folders)
              OR EXISTS (SELECT FROM indexing.bulk_index_jobs)
              OR EXISTS (SELECT FROM ai.embedding_profiles WHERE is_active AND is_default)
            THEN 'complete' ELSE 'embedding' END;

-- Existing administrators may have finished installation before adding any
-- data. Isolated indexing-schema migrations can run without the Console schema.
DO $$
BEGIN
    IF to_regclass('admin.identity_bootstrap') IS NOT NULL THEN
        UPDATE indexing.first_index_setup SET step='complete'
        WHERE EXISTS (SELECT FROM admin.identity_bootstrap WHERE status IN ('complete','awaiting_login_verification'));
    END IF;
END $$;

-- migrate:down
DROP TABLE indexing.first_index_setup;
