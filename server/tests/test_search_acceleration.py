"""Exercise online index building and query behavior through SearchIndexes.

Pytest runs unit checks locally and PostgreSQL integration cases against an
explicitly selected test database, where the fixture replaces indexing data.
"""
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
from shared.search_indexes import SearchIndexes, vector_spec, available, record_timing
from shared.embedding_space import embedding_space
from app.services.search_candidates import candidates, candidate_query


@pytest.mark.parametrize('dimensions,kind', [(384,'vector'), (2000,'vector'), (2001,'halfvec'), (3072,'halfvec'), (4001,None)])
def test_dimension_index_strategy(dimensions, kind):
    """
    GIVEN search acceleration with the supplied dimensions, kind cases.
    WHEN bool() runs.
    THEN spec['supported'] equals bool() and kind + '_cosine_ops' appears in
      spec['definition'].
    """
    spec = vector_spec(uuid4(), {'model_reference':'fixture','vector_dimensions':dimensions})
    assert spec['supported'] == bool(kind)
    if kind:
        assert kind + '_cosine_ops' in spec['definition']
        assert 'CREATE INDEX CONCURRENTLY' in spec['definition']


def test_predicate_and_expression_are_shared_and_safely_quoted():
    """
    GIVEN the search acceleration case configured with spec and query.
    WHEN spec['predicate'].as_string() runs.
    THEN predicate and expression are shared and safely quoted.
    """
    spec = vector_spec(uuid4(), {'model_reference':"test'; DROP TABLE x;--", 'vector_dimensions':3})
    query = candidate_query(spec, True).as_string()
    assert spec['predicate'].as_string() in query
    assert spec['expression'].as_string() in query
    assert 'DROP TABLE' not in query
    assert 'MATERIALIZED' in query


@pytest.fixture(scope='module')
def database():
    url = os.environ.get('PIPELINE_TEST_DATABASE_URL')
    if not url:
        pytest.skip('isolated PostgreSQL required')
    assert conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_')
    with psycopg.connect(url) as conn:
        conn.execute('CREATE EXTENSION IF NOT EXISTS vector; DROP SCHEMA IF EXISTS indexing CASCADE; DROP SCHEMA IF EXISTS crawl CASCADE')
        conn.execute('CREATE SCHEMA crawl; CREATE TABLE crawl.folders(id uuid PRIMARY KEY,is_active boolean DEFAULT true)')
        from tests.index_version_fixtures import install_ai_schema
        install_ai_schema(conn)
        for migration in sorted(Path('deployment/sql/migrations/indexing').glob('*.sql')):
            conn.execute(migration.read_text().split('-- migrate:down')[0])
        conn.execute('TRUNCATE indexing.index_versions CASCADE')
        version, folder = uuid4(), uuid4()
        profile = {'model_reference':'fixture', 'vector_dimensions':64}
        conn.execute("INSERT INTO indexing.index_versions(id,role,profile) VALUES(%s,'active',%s::jsonb)",(version,json.dumps(profile)))
        conn.execute('INSERT INTO crawl.folders(id) VALUES(%s)', (folder,))
        conn.execute('SELECT setseed(.42)')
        conn.execute("INSERT INTO indexing.documents(id,folder_id,file_path,file_name) SELECT md5(n::text)::uuid,%s, '/data/rokorag/sources/native/' || %s || '/folder/' || n || '.txt','document-' || n || '.txt' FROM generate_series(1,12000) n", (folder,str(folder)))
        conn.execute("INSERT INTO indexing.index_text_chunks(document_id,generation_id,chunk_index,chunk_text) SELECT id,id,0,repeat(file_name,20) FROM indexing.documents")
        conn.execute('INSERT INTO indexing.index_documents SELECT %s,id,id FROM indexing.documents', (version,))
        conn.execute("INSERT INTO indexing.index_vectors(index_id,document_id,generation_id,chunk_index,embedding,embedding_space) SELECT %s,id,id,0, ARRAY(SELECT random()+length(d.file_name)*0 FROM generate_series(1,64))::vector,%s FROM indexing.documents d", (version,embedding_space(profile)))
        conn.execute('ANALYZE indexing.index_vectors; ANALYZE indexing.documents; ANALYZE indexing.index_documents; ANALYZE indexing.index_text_chunks')
    yield url, version, profile


@pytest.mark.postgres
def test_real_build_plan_recall_and_lifecycle(database):
    """
    GIVEN a populated version and nondefault PostgreSQL maintenance settings,
    WHEN the worker builds its indexes, THEN the build connection retains those
    settings, publishes ready indexes, and serves accurate vector candidates.
    """
    url, version, profile = database
    service = SearchIndexes(make_conninfo(url, options="-c maintenance_work_mem=96MB -c max_parallel_maintenance_workers=1"))
    spec = vector_spec(version, profile)
    with psycopg.connect(url) as conn:
        assert available(conn, spec) == (False, 'index_not_ready')
    started = time.monotonic()
    observed = []
    execute = psycopg.Connection.execute

    def observe_build(conn, query, *args, **kwargs):
        """Sample live backend settings immediately before running the vector index DDL."""
        if query == spec['definition']:
            observed.append(execute(conn, "SELECT current_setting('maintenance_work_mem') AS memory, "
                                    "current_setting('max_parallel_maintenance_workers') AS workers").fetchone())
        return execute(conn, query, *args, **kwargs)

    with patch.object(psycopg.Connection, 'execute', observe_build):
        for _ in range(6):
            service.tick()
    assert observed == [{'memory': '96MB', 'workers': '1'}]
    build_seconds = time.monotonic()-started
    status = service.overview()
    assert len(status['jobs']) == 5
    assert all(j['state']=='ready' for j in status['jobs']), status['jobs']
    recall, exact_ms, ann_ms = [], [], []
    with psycopg.connect(url) as conn:
        assert available(conn,spec) == (True,'')
        samples = conn.execute('SELECT embedding::text FROM indexing.index_vectors ORDER BY id LIMIT 20').fetchall()
        for (sample,) in samples:
            vector=json.loads(sample)
            start=time.monotonic(); exact=candidates(conn,spec,vector,False); exact_ms.append((time.monotonic()-start)*1000)
            start=time.monotonic(); ann=candidates(conn,spec,vector,True); ann_ms.append((time.monotonic()-start)*1000)
            recall.append(len({r[1] for r in exact[:10]} & {r[1] for r in ann[:10]})/10)
        plan=conn.execute(sql.SQL('EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ')+candidate_query(spec,True),(sample,sample),prepare=False).fetchone()[0]
        assert spec['name'] in json.dumps(plan), plan
    assert sum(recall)/len(recall)>=.95
    print(json.dumps({'build_seconds':build_seconds,'mean_recall_at_10':sum(recall)/len(recall),
        'exact_p95_ms':sorted(exact_ms)[18],'ann_p95_ms':sorted(ann_ms)[18],
        'indexes_bytes':sum(j['bytes'] or 0 for j in status['jobs'])}))
    service.configure(True)
    with psycopg.connect(url) as conn:
        assert available(conn,spec)==(False,'administrator_exact')
    service.configure(False)
    # Lost physical index is reconstructed without re-embedding anything.
    with psycopg.connect(url,autocommit=True) as conn:
        conn.execute(sql.SQL('DROP INDEX CONCURRENTLY indexing.{}').format(sql.Identifier(spec['name'])))
    service.tick()
    with psycopg.connect(url) as conn:
        assert available(conn,spec)==(True,'')


@pytest.mark.postgres
def test_real_permission_fallback_and_diagnostics(database):
    """
    GIVEN the search acceleration case configured with auth.
    WHEN SearchService().search_authorized() runs.
    THEN result['results'] equals [] and auth.validate receives the expected call.
    """
    from app.services.search_service import SearchService
    from app.schemas.search import SearchRequest
    url,version,profile=database
    auth=Mock()
    auth.allow_all_documents=False
    auth.authorize.side_effect=lambda token,files: [False]*len(files)
    with patch('app.services.search_service.settings',SimpleNamespace(database_url=url)), \
         patch('app.services.index_version_service.validate_profile',side_effect=lambda p:p), \
         patch('app.services.search_service.query_vector',return_value=[1.]*64):
        result=SearchService().search_authorized(SearchRequest(query='private query',limit=10),'secret-token',auth)
    assert result['results']==[]
    auth.validate.assert_called_once_with('secret-token')
    from shared.search_indexes import _timings
    _timings.join()
    status=SearchIndexes(url).overview()
    assert status['timings'][0]['mode']=='hnsw_then_exact'
    assert 'private query' not in str(status) and 'secret-token' not in str(status)


def test_timing_failure_cannot_fail_request():
    """
    GIVEN the search acceleration fixtures used by this case.
    WHEN record_timing() runs.
    THEN timing failure cannot fail request.
    """
    with patch('shared.search_indexes.psycopg.connect',side_effect=RuntimeError('offline')):
        record_timing('invalid',{})


@pytest.mark.postgres
def test_metadata_plans(database):
    """
    GIVEN the search acceleration fixtures used by this case.
    WHEN conn.execute() runs.
    THEN expected appears in json.dumps().
    """
    url, version, profile = database
    with psycopg.connect(url) as conn:
        for statement, expected in [
            ("SELECT id FROM indexing.documents WHERE lower(file_name) LIKE '%document-11999%'", 'rr_search_filename_contains'),
            ("SELECT id FROM indexing.documents WHERE lower(file_path) LIKE '/nonexistent/%'", 'rr_search_path_prefix'),
            ("SELECT index_id FROM indexing.index_documents WHERE document_id=md5('12')::uuid", 'rr_search_documents_reverse'),
            ("SELECT id FROM indexing.index_vectors WHERE document_id=md5('12')::uuid", 'rr_search_vectors_reverse'),
        ]:
            plan = conn.execute('EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ' + statement).fetchone()[0]
            assert expected in json.dumps(plan)


@pytest.mark.postgres
def test_invalid_interrupted_index_is_rebuilt(database):
    """
    GIVEN the search acceleration case configured with spec.
    WHEN conn.execute() runs.
    THEN invalid interrupted index is rebuilt.
    """
    url,version,profile=database
    spec=vector_spec(version,profile)
    with psycopg.connect(url,autocommit=True) as conn:
        conn.execute(sql.SQL('DROP INDEX CONCURRENTLY indexing.{}').format(sql.Identifier(spec['name'])))
        # Failed concurrent DDL leaves a genuine invalid catalog entry, as an
        # interrupted HNSW build does. The registry already owns this name.
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(sql.SQL('CREATE UNIQUE INDEX CONCURRENTLY {} ON indexing.index_vectors ((1))').format(sql.Identifier(spec['name'])))
        assert not available(conn,spec)[0]
    SearchIndexes(url).tick()
    with psycopg.connect(url) as conn:
        assert available(conn,spec)==(True,'')


@pytest.mark.postgres
def test_halfvec_build_and_retirement_preserves_unmanaged_indexes(database):
    """
    GIVEN the search acceleration case configured with version and profile.
    WHEN conn.execute() runs.
    THEN halfvec build and retirement preserves unmanaged indexes.
    """
    url, _, _ = database
    version = uuid4()
    profile = {'model_reference': 'large-fixture', 'vector_dimensions': 3072}
    spec = vector_spec(version, profile)
    with psycopg.connect(url) as conn:
        conn.execute("INSERT INTO indexing.index_versions(id,role,profile) VALUES(%s,'building',%s::jsonb)", (version,json.dumps(profile)))
        conn.execute('INSERT INTO indexing.index_documents SELECT %s,document_id,generation_id FROM indexing.index_documents LIMIT 50', (version,))
        conn.execute("INSERT INTO indexing.index_vectors(index_id,document_id,generation_id,chunk_index,embedding,embedding_space) SELECT %s,document_id,generation_id,0,array_fill(1::real,ARRAY[3072])::vector,%s FROM indexing.index_documents WHERE index_id=%s", (version,embedding_space(profile),version))
        conn.execute('CREATE INDEX customer_document_name ON indexing.documents(file_name)')
    service = SearchIndexes(url)
    service.tick()
    with psycopg.connect(url) as conn:
        assert available(conn,spec)==(True,'')
        assert len(candidates(conn,spec,[1.]*3072,True))==50
        conn.execute('DELETE FROM indexing.index_versions WHERE id=%s',(version,))
    service.tick()
    with psycopg.connect(url) as conn:
        assert conn.execute('SELECT to_regclass(%s)', ('indexing.'+spec['name'],)).fetchone()[0] is None
        assert conn.execute("SELECT to_regclass('indexing.customer_document_name')").fetchone()[0]


@pytest.mark.postgres
def test_retry_does_not_replace_name_collision(database):
    """
    GIVEN the search acceleration case configured with version and profile.
    WHEN conn.execute() runs.
    THEN retry does not replace name collision.
    """
    url, _, _ = database
    version = uuid4()
    profile = {'model_reference':'collision', 'vector_dimensions':3}
    spec = vector_spec(version,profile)
    with psycopg.connect(url) as conn:
        conn.execute("INSERT INTO indexing.index_versions(id,role,profile) VALUES(%s,'building',%s::jsonb)", (version,json.dumps(profile)))
        conn.execute(sql.SQL('CREATE INDEX {} ON indexing.documents(file_name)').format(sql.Identifier(spec['name'])))
    service=SearchIndexes(url)
    service.tick()
    service.retry(spec['name'])
    service.tick()
    job=next(j for j in service.overview()['jobs'] if j['name']==spec['name'])
    assert job['state']=='failed' and not job['owned']
    with psycopg.connect(url) as conn:
        conn.execute('DELETE FROM indexing.index_versions WHERE id=%s',(version,))
    service.tick()
    with psycopg.connect(url) as conn:
        assert conn.execute('SELECT to_regclass(%s)',('indexing.'+spec['name'],)).fetchone()[0]


def test_console_controls_require_administrator():
    """
    GIVEN requests from an ordinary Console principal and an administrator.
    WHEN each attempts to enable exact-only database search.
    THEN the ordinary request is forbidden and the administrator request changes the
      search mode.
    """
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from console.search_indexes import router
    from shared.audit_context import AuditContext
    from tests.console_auth_fixtures import administrator_principal, confirmed_native_audit
    app=FastAPI()
    @app.middleware('http')
    async def identity(request: Request, call_next):
        principal = administrator_principal()
        principal.is_indexing_administrator = request.headers.get('X-Test-Admin') == 'true'
        request.state.principal = principal
        request.state.audit_context = AuditContext.from_principal(principal)
        return await call_next(request)
    app.include_router(router)
    with patch.dict(os.environ,{'DATABASE_URL':'test'}), patch('console.search_indexes.SearchIndexes') as service, confirmed_native_audit():
        service.return_value.overview.return_value={'jobs':[], 'timings':[], 'sample_count':0,'succeeded_count':0,
            'exact_only':True,'summaries':{key:{'median':None,'p95':None} for key in ('embedding_ms','database_ms','authorization_ms','total_ms')}}
        client=TestClient(app)
        assert client.post('/admin/indexing/database-indexes',data={'action':'mode','exact':'on'}).status_code==403
        service.return_value.configure.assert_not_called()
        response=client.post('/admin/indexing/database-indexes',data={'action':'mode','exact':'on'},headers={'X-Test-Admin':'true'})
        assert response.status_code==200
        service.return_value.configure.assert_called_once_with(True)


@pytest.mark.postgres
def test_active_folder_and_generation_filters_apply_to_both_paths(database):
    """
    GIVEN the search acceleration case configured with spec.
    WHEN conn.execute() runs.
    THEN candidates() equals [].
    """
    url,version,profile=database
    spec=vector_spec(version,profile)
    with psycopg.connect(url) as conn:
        conn.execute('UPDATE crawl.folders SET is_active=false')
        for approximate in (False,True):
            assert candidates(conn,spec,[1.]*64,approximate)==[]
        conn.execute('UPDATE crawl.folders SET is_active=true')
        conn.execute('UPDATE indexing.index_documents SET generation_id=%s WHERE index_id=%s', (uuid4(),version))
        for approximate in (False,True):
            assert candidates(conn,spec,[1.]*64,approximate)==[]
        conn.rollback()


@pytest.mark.postgres
def test_timeout_does_not_trigger_exact_fallback(database):
    """
    GIVEN the search acceleration fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN timeout does not trigger exact fallback.
    """
    from app.services.search_service import SearchService
    from app.schemas.search import SearchRequest
    url,_,_=database
    with patch('app.services.search_service.settings',SimpleNamespace(database_url=url)), \
         patch('app.services.index_version_service.validate_profile',side_effect=lambda p:p), \
         patch('app.services.search_service.query_vector',return_value=[1.]*64), \
         patch('shared.search_indexes.enqueue_timing'), \
         patch('app.services.search_candidates.candidates',side_effect=psycopg.errors.QueryCanceled('timeout')) as query:
        with pytest.raises(psycopg.errors.QueryCanceled):
            SearchService().search_authorized(SearchRequest(query='test',limit=10),'test',Mock())
        query.assert_called_once()
