import asyncio
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from psycopg.conninfo import conninfo_to_dict
import pytest

from app.schemas.search import SearchRequest
from shared.document_listing import DocumentListInput
from mcp_service.client import SearchInput, SearchClient


@pytest.mark.parametrize('model', [SearchRequest, SearchInput, DocumentListInput])
def test_extensions_normalize_consistently(model):
    """
    GIVEN document extensions with the supplied model cases.
    WHEN model() runs.
    THEN model(**extra).extensions equals [] and extensions equals ['jpeg', 'jpg'].
    """
    extra = {} if model is DocumentListInput else {'query': 'RokoRAG'}
    assert model(**extra).extensions == []
    assert model(**extra, extensions=[' .JPG ', 'jpeg', 'JPG']).extensions == ['jpeg', 'jpg']
    assert model(**extra, extensions=['C++', 'a_b', 'x-y']).extensions == ['a_b', 'c++', 'x-y']


@pytest.mark.parametrize('values', [[''], ['.'], ['*.jpg'], ['a/b'], ['a\\b'], ['jpg.png'],
                                   ['a' * 33], ['jpg'] * 21, [1], None, 'jpg'])
@pytest.mark.parametrize('model', [SearchRequest, SearchInput, DocumentListInput])
def test_invalid_extensions_rejected(model, values):
    """
    GIVEN document extensions with the supplied values, model cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    extra = {} if model is DocumentListInput else {'query': 'RokoRAG'}
    with pytest.raises(ValueError):
        model(**extra, extensions=values)


@pytest.mark.parametrize('provider', ['claude', 'openai', 'direct'])
def test_mcp_schema_and_forwarding(provider):
    """
    GIVEN document extensions with the supplied provider cases.
    WHEN asyncio.run() runs.
    THEN request.headers['X-RokoRAG-Chat-Provider'] equals provider and
      body['extensions'] equals ['jpeg', 'jpg'].
    """
    from mcp_service.config import Settings
    from mcp_service.server import create_server

    async def invoke():
        calls = []
        def handler(request):
            body = json.loads(request.content)
            calls.append((request.url.path, body))
            assert request.headers['X-RokoRAG-Chat-Provider'] == provider
            assert body['extensions'] == ['jpeg', 'jpg']
            if request.url.path.endswith('/list'):
                result = {'next_cursor': None}
            else:
                assert body['max_tokens'] == 16000
                assert body['max_excerpts_per_document'] == 3
                assert body['limit'] == 50
                assert body['exclude_document_ids'] == ['11111111-1111-1111-1111-111111111111']
                result = {'truncated': False}
            return httpx.Response(200, json=dict(request_id=str(uuid4()), results=[], subject_verified=True, **result))
        settings = Settings('http://backend', issuer='https://chat.example.test', provider=provider)
        server = create_server(settings, SearchClient(settings, httpx.MockTransport(handler)))
        tools = {tool.name: tool for tool in await server.list_tools()}
        assert tools['search'].inputSchema['properties']['limit']['maximum'] == 50
        for name, args in [('search', {'query': 'RokoRAG', 'limit': 50, 'max_tokens': 16000,
                'max_excerpts_per_document': 3, 'exclude_document_ids': ['11111111-1111-1111-1111-111111111111']}),
                ('list_documents', {'name_contains': 'RokoRAG'})]:
            assert tools[name].inputSchema['properties']['extensions']['maxItems'] == 20
            with patch('mcp.server.auth.middleware.auth_context.get_access_token', return_value=SimpleNamespace(token='token')):
                await server.call_tool(name, dict(args, extensions=['.JPG', 'jpeg', 'jpg']))
        assert len(calls) == 2
    asyncio.run(invoke())


@pytest.fixture(scope='module')
def database():
    url = os.environ.get('PIPELINE_TEST_DATABASE_URL')
    if not url:
        pytest.skip('isolated PostgreSQL required')
    assert conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_')
    from tests.index_version_fixtures import install_ai_schema
    from shared.embedding_space import embedding_space
    from shared.search_indexes import vector_spec
    version, folder = uuid4(), uuid4()
    profile = {'model_reference': 'extension-fixture', 'vector_dimensions': 3}
    with psycopg.connect(url) as conn:
        conn.execute('CREATE EXTENSION IF NOT EXISTS vector; DROP SCHEMA IF EXISTS indexing CASCADE; DROP SCHEMA IF EXISTS crawl CASCADE')
        conn.execute('CREATE SCHEMA crawl; CREATE TABLE crawl.folders(id uuid PRIMARY KEY,is_active boolean DEFAULT true)')
        install_ai_schema(conn)
        for file in sorted(Path('deployment/sql/migrations/indexing').glob('*.sql')):
            if file.name.startswith('036_'):
                # A saved unfiltered cursor must survive the new column default.
                conn.execute("INSERT INTO indexing.document_listing_cursors(token_hash,last_document_id,name_contains,path_prefix) VALUES(%s,%s,'','')",
                             (hashlib.sha256(('z'*43).encode()).hexdigest(), '00000000-0000-0000-0000-000000000000'))
            conn.execute(file.read_text().split('-- migrate:down')[0])
        conn.execute('TRUNCATE indexing.index_versions CASCADE')
        conn.execute("INSERT INTO indexing.index_versions(id,role,profile) VALUES(%s,'active',%s::jsonb)", (version, json.dumps(profile)))
        conn.execute('INSERT INTO crawl.folders(id) VALUES(%s)', (folder,))
        # Over a candidate window of PNGs, all closer than the JPEGs.
        conn.execute("INSERT INTO indexing.documents(id,folder_id,file_path,file_name) SELECT md5(n::text)::uuid,%s,'/folder/'||n||'.png','RokoRAG-'||n||'.png' FROM generate_series(1,1200) n", (folder,))
        for name in ['RokoRAG.jpg', 'RokoRAG.JPEG', 'RokoRAG.scan.JPG', 'photo.jpg.png', 'README', '.jpg']:
            conn.execute('INSERT INTO indexing.documents(id,folder_id,file_path,file_name) VALUES(%s,%s,%s,%s)', (uuid4(), folder, '/folder/' + name, name))
        conn.execute("INSERT INTO indexing.index_text_chunks(document_id,generation_id,chunk_index,chunk_text) SELECT id,id,0,file_name FROM indexing.documents")
        conn.execute('INSERT INTO indexing.index_documents SELECT %s,id,id FROM indexing.documents', (version,))
        conn.execute("INSERT INTO indexing.index_vectors(index_id,document_id,generation_id,chunk_index,embedding,embedding_space) SELECT %s,id,id,0,CASE WHEN lower(file_name) LIKE '%%.png' THEN '[1,0,0]'::vector ELSE '[0,1,0]'::vector END,%s FROM indexing.documents", (version, embedding_space(profile)))
        conn.execute('ANALYZE indexing.documents; ANALYZE indexing.index_vectors; ANALYZE indexing.index_documents')
    spec = vector_spec(version, profile)
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(spec['definition'])
    return url, spec


@pytest.mark.postgres
def test_postgres_exact_and_hnsw_filter_before_candidate_limit(database):
    """
    GIVEN the document extensions fixtures used by this case.
    WHEN candidates() runs.
    THEN len() equals 1001 and {row[4] for row in rows} equals expected.
    """
    from app.services.search_candidates import candidates
    url, spec = database
    expected = {'RokoRAG.jpg', 'RokoRAG.JPEG', 'RokoRAG.scan.JPG'}
    with psycopg.connect(url) as conn:
        assert len(candidates(conn, spec, [1,0,0], False)) == 1001
        for approximate in [False, True]:
            rows = candidates(conn, spec, [1,0,0], approximate, ['jpg', 'jpeg'])
            assert {row[4] for row in rows} == expected


@pytest.mark.postgres
def test_postgres_listing_cursor_and_index(database):
    """
    GIVEN the document extensions case configured with repo and request.
    WHEN conn.execute() runs.
    THEN len() equals 3 and [r[0] for r in continued] equals [r[0] for r in rows[1:]].
    """
    from app.services.document_listing_service import DocumentListingRepository, InvalidListingCursor, DocumentListingService
    from shared.document_filters import EXTENSION_SQL
    from unittest.mock import Mock
    url, _ = database
    repo = DocumentListingRepository(url)
    request = DocumentListInput(name_contains='RokoRAG', path_prefix='/folder', extensions=['.JPG', 'jpeg'], limit=1)
    rows = repo.candidates(request)
    assert len(rows) == 3
    token = repo.continuation(rows[0][0], request)
    continued = repo.candidates(DocumentListInput(cursor=token, name_contains='RokoRAG', path_prefix='/folder', extensions=['JPEG', '.jpg']))
    assert [r[0] for r in continued] == [r[0] for r in rows[1:]]
    with pytest.raises(InvalidListingCursor):
        repo.candidates(DocumentListInput(cursor=token, name_contains='RokoRAG', path_prefix='/folder', extensions=['png']))
    assert len(repo.candidates(DocumentListInput(cursor='z'*43))) == 1001
    with psycopg.connect(url) as conn:
        plan = conn.execute('EXPLAIN (ANALYZE, FORMAT JSON) SELECT id FROM indexing.documents d WHERE ' + EXTENSION_SQL + " = ANY(%s::text[]) ORDER BY id LIMIT 25", (['jpg', 'jpeg'],)).fetchone()[0]
        assert 'documents_extension_id_idx' in json.dumps(plan)
    # Filtering does not bypass permission trimming, even for a matching extension.
    auth = Mock(allow_all_documents=True)
    auth.authorize.side_effect = lambda token, files: [False] * len(files)
    result = DocumentListingService(repo).list_authorized(request, 'token', auth)
    assert result.results == []
    auth.validate.assert_called_once_with('token')


@pytest.mark.postgres
def test_search_fallback_keeps_extensions_and_permission_checks(database):
    """
    GIVEN the document extensions case configured with auth.
    WHEN SearchService().search_authorized() runs.
    THEN search fallback keeps extensions and permission checks.
    """
    from app.services.search_service import SearchService
    from app.services.search_candidates import candidates
    from unittest.mock import Mock
    from shared.search_indexes import _timings
    url, _ = database
    auth = Mock(allow_all_documents=True)
    auth.authorize.side_effect = lambda token, files: [False] * len(files)
    with patch('app.services.search_service.settings', SimpleNamespace(database_url=url)), \
         patch('app.services.index_version_service.validate_profile', side_effect=lambda p: p), \
         patch('shared.search_indexes.available', return_value=(True, '')), \
         patch('app.services.search_service.query_vector', return_value=[1,0,0]), \
         patch('app.services.search_candidates.candidates', wraps=candidates) as fetch:
        result = SearchService().search_authorized(SearchRequest(query='RokoRAG', extensions=['.JPG', 'jpeg']), 'token', auth)
    assert result['results'] == []
    assert [(c.args[3], c.args[4]) for c in fetch.call_args_list] == [(True, ['jpeg', 'jpg']), (False, ['jpeg', 'jpg'])]
    auth.authorize.assert_called_once()
    auth.validate.assert_called_once_with('token')
    _timings.join()
