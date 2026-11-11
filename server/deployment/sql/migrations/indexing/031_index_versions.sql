-- migrate:up
-- Workers must be quiesced while adopting the existing index and staged jobs.
CREATE TABLE indexing.index_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    role text NOT NULL CHECK (role IN ('active','prior','building')),
    profile jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    activated_at timestamptz,
    retired_at timestamptz,
    expires_at timestamptz
);
CREATE UNIQUE INDEX index_version_role ON indexing.index_versions(role);
CREATE TABLE indexing.index_retention (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    days integer NOT NULL DEFAULT 7 CHECK (days BETWEEN 1 AND 365),
    last_switch_at timestamptz
);
INSERT INTO indexing.index_retention(singleton) VALUES (true);
-- Text outlives vectors, including manual deletion/expiry of the prior index.
CREATE TABLE indexing.index_text_chunks (
    document_id uuid NOT NULL REFERENCES indexing.documents(id) ON DELETE CASCADE,
    generation_id uuid NOT NULL,
    chunk_index integer NOT NULL,
    chunk_text text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (document_id,generation_id,chunk_index)
);
CREATE TABLE indexing.index_documents (
    index_id uuid NOT NULL REFERENCES indexing.index_versions(id) ON DELETE CASCADE,
    document_id uuid NOT NULL REFERENCES indexing.documents(id) ON DELETE CASCADE,
    generation_id uuid NOT NULL,
    PRIMARY KEY (index_id,document_id)
);
CREATE TABLE indexing.index_vectors (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    index_id uuid NOT NULL REFERENCES indexing.index_versions(id) ON DELETE CASCADE,
    document_id uuid NOT NULL,
    generation_id uuid NOT NULL,
    chunk_index integer NOT NULL,
    embedding public.vector NOT NULL,
    embedding_space text,
    UNIQUE (index_id,document_id,generation_id,chunk_index),
    FOREIGN KEY(document_id,generation_id,chunk_index)
      REFERENCES indexing.index_text_chunks(document_id,generation_id,chunk_index) ON DELETE CASCADE
);
CREATE INDEX index_vectors_membership ON indexing.index_vectors(index_id,document_id);
INSERT INTO indexing.index_versions(role,profile,activated_at)
SELECT 'active',jsonb_build_object('route_type',route_type,
    'model_reference',COALESCE(litellm_model_id,fastembed_model_name),
    'vector_dimensions',vector_dimensions,'embedding_batch_size',embedding_batch_size,
    'chunk_chars',chunk_chars,'chunk_target_tokens',chunk_target_tokens),now()
FROM ai.embedding_profiles WHERE is_default AND is_active;
UPDATE indexing.documents SET embedding_generation_id=gen_random_uuid()
WHERE status='indexed' AND embedding_generation_id IS NULL;
INSERT INTO indexing.index_text_chunks(document_id,generation_id,chunk_index,chunk_text)
SELECT d.id,d.embedding_generation_id,c.chunk_index,c.chunk_text
FROM indexing.documents d JOIN indexing.document_chunks c ON c.document_id=d.id
WHERE d.status='indexed' AND (c.embedding_generation_id=d.embedding_generation_id OR c.embedding_generation_id IS NULL);
INSERT INTO indexing.index_documents
SELECT v.id,d.id,d.embedding_generation_id FROM indexing.documents d
CROSS JOIN indexing.index_versions v WHERE d.status='indexed';
INSERT INTO indexing.index_vectors(index_id,document_id,generation_id,chunk_index,embedding,embedding_space)
SELECT v.id,t.document_id,t.generation_id,t.chunk_index,c.embedding,c.embedding_space
FROM indexing.index_versions v CROSS JOIN indexing.index_text_chunks t
JOIN indexing.document_chunks c ON c.document_id=t.document_id AND c.chunk_index=t.chunk_index
WHERE c.embedding IS NOT NULL;
-- Legacy rows remain a pipeline staging area, not the searchable index.
ALTER TABLE indexing.embedding_rebuild_jobs
    ADD COLUMN index_id uuid REFERENCES indexing.index_versions(id) ON DELETE SET NULL,
    ADD COLUMN operation text NOT NULL DEFAULT 'reindex' CHECK (operation IN ('reindex','full')),
    ADD COLUMN retry_after timestamptz,
    ADD COLUMN activated boolean NOT NULL DEFAULT false;
ALTER TABLE indexing.embedding_rebuild_jobs DROP CONSTRAINT embedding_rebuild_jobs_status_check;
ALTER TABLE indexing.embedding_rebuild_jobs ADD CHECK
    (status IN ('queued','running','failed','paused','review','completed','cancelled'));
DROP INDEX indexing.embedding_rebuild_one_pending;
CREATE UNIQUE INDEX embedding_rebuild_one_pending ON indexing.embedding_rebuild_jobs((true))
WHERE NOT activated AND status IN ('queued','running','failed','paused','review');
ALTER TABLE indexing.embedding_rebuild_items
    ADD COLUMN attempts integer NOT NULL DEFAULT 0,
    ADD COLUMN retry_after timestamptz,
    ADD COLUMN result_generation_id uuid NOT NULL DEFAULT gen_random_uuid(),
    ADD COLUMN error_kind text;
ALTER TABLE indexing.embedding_rebuild_items DROP CONSTRAINT embedding_rebuild_items_status_check;
ALTER TABLE indexing.embedding_rebuild_items ADD CHECK
    (status IN ('pending','completed','failed','waiting'));
INSERT INTO indexing.index_versions(role,profile)
SELECT 'building',target_profile FROM indexing.embedding_rebuild_jobs
WHERE status IN ('queued','running','failed');
UPDATE indexing.embedding_rebuild_jobs j SET index_id=v.id
FROM indexing.index_versions v WHERE v.role='building' AND j.status IN ('queued','running','failed');
INSERT INTO indexing.index_text_chunks(document_id,generation_id,chunk_index,chunk_text)
SELECT s.document_id,i.result_generation_id,s.chunk_index,s.chunk_text
FROM indexing.embedding_rebuild_chunks s JOIN indexing.embedding_rebuild_items i
ON i.job_id=s.job_id AND i.document_id=s.document_id
JOIN indexing.embedding_rebuild_jobs j ON j.id=s.job_id
WHERE j.index_id IS NOT NULL AND i.status='completed';
INSERT INTO indexing.index_vectors(index_id,document_id,generation_id,chunk_index,embedding,embedding_space)
SELECT j.index_id,s.document_id,i.result_generation_id,s.chunk_index,s.embedding,j.target_space
FROM indexing.embedding_rebuild_chunks s JOIN indexing.embedding_rebuild_items i
ON i.job_id=s.job_id AND i.document_id=s.document_id
JOIN indexing.embedding_rebuild_jobs j ON j.id=s.job_id
WHERE j.index_id IS NOT NULL AND i.status='completed';
INSERT INTO indexing.index_documents
SELECT j.index_id,i.document_id,i.result_generation_id FROM indexing.embedding_rebuild_items i
JOIN indexing.embedding_rebuild_jobs j ON j.id=i.job_id
WHERE j.index_id IS NOT NULL AND i.status='completed';
-- Keep unknown previous failures explicitly paused until an admin retries them.
UPDATE indexing.embedding_rebuild_jobs SET status='paused' WHERE status='failed';
UPDATE indexing.embedding_rebuild_items i SET source_generation_id=d.embedding_generation_id
FROM indexing.documents d WHERE d.id=i.document_id AND i.source_generation_id IS NULL;
DELETE FROM indexing.embedding_rebuild_chunks;
UPDATE indexing.document_chunks SET embedding=NULL;

-- migrate:down
-- Downgrade after versioned writes is unsafe: old binaries cannot select versions.
DO $$ BEGIN RAISE EXCEPTION 'Restore a pre-upgrade database backup to downgrade index versions'; END $$;
