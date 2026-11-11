# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Seed synthetic MCP retrieval fixtures using the active embedding model.

Run inside the backend environment. Does not scan or modify user documents.
This exercises embedding and persistence, not document parsing or job scheduling.
"""
import hashlib
import json
import sys
from pathlib import Path
from uuid import UUID, uuid4

import psycopg

if __package__ in {None, ''}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.services.embedding_service import EmbeddingService
from app.services.persistence_service import PersistenceService
from app.services.pipeline_steps import _embed_local, _resolve_embedding_profile
from shared.embedding_space import embedding_space

FOLDER = UUID('830f94dd-7d37-498b-bde7-c06c339a78b0')
OTHER_FOLDER = UUID('60ca1e18-00dd-4f9c-a815-db1c50a0c55a')
SOURCE = UUID('b79b97c9-6c27-4698-9bf7-5cba214d341a')
ROOT = '/data/rokorag/sources/mcp-synthetic'
DOCUMENTS = {
    'aurora.txt': 'Synthetic test document. The Aurora observatory opens on Tuesdays at 09:30. Its visitor code is ORBIT-742.',
    'returns.txt': 'Synthetic test document. The fictional Cedar shop accepts returns within 17 days. Refunds take 6 business days.',
    'expedition.txt': 'Synthetic test document. Project Lantern departs on 14 November 2031. Bring a violet compass and three water bottles.',
}


def main():
    profile = _resolve_embedding_profile()
    # Embed everything before changing the database. Never reuse query-mode vectors.
    fixtures = [(FOLDER, 'visible/' + name, text) for name, text in DOCUMENTS.items()]
    fixtures.append((OTHER_FOLDER, 'excluded/private.txt',
                     'Synthetic excluded document. The hidden sentinel is EXCLUDED-CANARY-9381.'))
    vectors = []
    for _, name, text in fixtures:
        if profile['route_type'] == 'local_fastembed':
            vector = _embed_local(text, profile['model_reference'], profile['vector_dimensions'],
                                  {'file_path': name, 'chunk_index': 0,
                                   'generation_id': str(uuid4()), 'embedding_request_id': str(uuid4())})
        else:
            vector = EmbeddingService().embed_cloud(text, profile['model_reference'], profile['vector_dimensions'])
        vectors.append(vector)
    with psycopg.connect(settings.database_url) as connection:
        # Fixed identities make reruns safe; fail on a path/identity collision.
        connection.execute(
            "INSERT INTO crawl.storage_sources(id,display_name,source_type,runtime_path,is_active) "
            "VALUES(%s,'MCP synthetic test','local_bind',%s,false) ON CONFLICT(id) DO NOTHING", (SOURCE, ROOT))
        assert connection.execute('SELECT runtime_path FROM crawl.storage_sources WHERE id=%s',
                                  (SOURCE,)).fetchone()[0] == ROOT
        persistence = PersistenceService(connection=connection)
        for folder, relative in [(FOLDER, 'visible'), (OTHER_FOLDER, 'excluded')]:
            connection.execute(
                'INSERT INTO crawl.folders(id,source_id,folder_path,relative_path,is_active) '
                'VALUES(%s,%s,%s,%s,false) ON CONFLICT(id) DO NOTHING',
                (folder, SOURCE, ROOT + '/' + relative, relative))
            assert connection.execute('SELECT source_id,relative_path FROM crawl.folders WHERE id=%s',
                                      (folder,)).fetchone() == (SOURCE, relative)
        for (folder, name, text), vector in zip(fixtures, vectors):
            path = ROOT + '/' + name
            generation = uuid4()
            persistence.begin_embedding_generation(path, generation, 1, folder)
            persistence.persist_generation_chunk(path, generation, 0, text, vector, embedding_space(profile))
            result = persistence.finish_generation({'generation_id': str(generation), 'chunk_count': 1,
                'event': {'file_path': path, 'source_modified_ns': 1, 'mime_type': 'text/plain',
                          'source_size_bytes': len(text.encode()), 'file_hash': hashlib.sha256(text.encode()).hexdigest()}})
            assert result['status'] == 'indexed'
    print(json.dumps({'test_folder_id': str(FOLDER), 'indexed_synthetic_documents': len(fixtures),
                      'visible_documents': len(DOCUMENTS), 'embedding_route': profile['route_type']}))


if __name__ == '__main__':
    main()
