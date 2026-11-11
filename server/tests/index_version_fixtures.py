"""Schema dependencies for isolated PostgreSQL fixtures (callers guard DB names)."""
from pathlib import Path


def install_ai_schema(connection):
    connection.execute('DROP SCHEMA IF EXISTS ai CASCADE')
    for migration in sorted(Path('deployment/sql/migrations/ai').glob('*.sql')):
        connection.execute(migration.read_text().split('-- migrate:down')[0])


def searchable_fixture_views(connection, *, chunks=False):
    # Lightweight repository fixtures model published membership independently
    # of production migration tests in test_index_versions.
    connection.execute("CREATE TABLE indexing.index_versions(id uuid PRIMARY KEY,role text); "
        "INSERT INTO indexing.index_versions VALUES ('00000000-0000-0000-0000-000000000001','active')")
    generation = 'd.embedding_generation_id' if chunks else 'd.id'
    connection.execute('CREATE VIEW indexing.index_documents AS SELECT v.id AS index_id,d.id AS document_id,'
        +generation+" AS generation_id FROM indexing.documents d CROSS JOIN indexing.index_versions v WHERE d.status='indexed'")
    if chunks:
        connection.execute('CREATE VIEW indexing.index_text_chunks AS SELECT document_id,embedding_generation_id AS generation_id,chunk_index,chunk_text FROM indexing.document_chunks')
        connection.execute('CREATE VIEW indexing.index_vectors AS SELECT c.id,v.id AS index_id,c.document_id,c.embedding_generation_id AS generation_id,c.chunk_index FROM indexing.document_chunks c CROSS JOIN indexing.index_versions v')
