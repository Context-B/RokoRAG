import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID, uuid4
import httpx
import psycopg
import pytest
from tests.test_document_extensions import database
from shared.collections import CollectionListInput
from shared.document_listing import DocumentListInput
from app.schemas.search import SearchRequest
from app.services.collection_service import CollectionService, CollectionUnavailable, InvalidCollectionCursor
from app.services.document_listing_service import DocumentListingRepository
from app.services.search_candidates import candidates


@pytest.fixture
def collections(database):
    url, spec = database
    with psycopg.connect(url) as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS crawl.storage_sources(id uuid PRIMARY KEY,display_name text,source_type text,is_active boolean,desired_active boolean)')
        conn.execute('ALTER TABLE crawl.folders ADD COLUMN IF NOT EXISTS source_id uuid; ALTER TABLE crawl.folders ADD COLUMN IF NOT EXISTS relative_path text')
        source = uuid4()
        conn.execute("INSERT INTO crawl.storage_sources VALUES(%s,'Source root','native_agent',true,true)", (source,))
        folder = conn.execute('SELECT folder_id FROM indexing.documents LIMIT 1').fetchone()[0]
        conn.execute("UPDATE crawl.folders SET source_id=%s,relative_path='Sales reports',is_active=true WHERE id=%s", (source,folder))
        root, nested = uuid4(), uuid4()
        conn.execute("INSERT INTO crawl.folders VALUES(%s,true,%s,'.'),(%s,true,%s,'Sales reports/Private')", (root,source,nested,source))
    yield url, spec, source, folder, root, nested
    with psycopg.connect(url) as conn:
        conn.execute('DELETE FROM crawl.folders WHERE id=ANY(%s)', ([root,nested],))


def auth():
    value = Mock(trace_files=True, allow_all_documents=False)
    value.authorize.side_effect = lambda token, files: [f['path'] != 'Sales reports/Private' for f in files]
    return value


@pytest.mark.postgres
def test_discovery_permission_pagination_and_no_paths(collections):
    """
    GIVEN the collections fixtures used by this case.
    WHEN seen.extend() runs.
    THEN {r.collection_id for r in seen} equals {folder, root} and {r.name for r in
      seen} equals {'Source root', 'Sales reports'}.
    """
    url, _, _, folder, root, nested = collections
    service, authorization = CollectionService(url), auth()
    cursor, seen = None, []
    while True:
        result = service.list_authorized(CollectionListInput(limit=1,cursor=cursor), 'token', authorization)
        seen.extend(result.results)
        cursor = result.next_cursor
        if not cursor:
            break
    assert {r.collection_id for r in seen} == {folder,root}
    assert {r.name for r in seen} == {'Source root','Sales reports'}
    assert all(set(r.model_dump()) == {'collection_id','name'} for r in seen)
    assert service.list_authorized(CollectionListInput(name_contains='sAlEs'), 'token', authorization).results[0].collection_id == folder
    authorization.validate.assert_called()
    with pytest.raises(InvalidCollectionCursor):
        service.list_authorized(CollectionListInput(cursor='z'*43), 'token', authorization)


@pytest.mark.postgres
def test_requested_collections_fail_closed_and_do_not_disclose_ids(collections):
    """
    GIVEN the collections fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN CollectionUnavailable is raised and RuntimeError is raised.
    """
    url, _, _, folder, _, nested = collections
    service, authorization = CollectionService(url), auth()
    service.require([folder], 'token', authorization)
    for ids in [[nested], [uuid4()], [folder,nested]]:
        with pytest.raises(CollectionUnavailable, match='One or more requested collections are unavailable'):
            service.require(ids, 'token', authorization)
    with psycopg.connect(url) as conn:
        conn.execute('UPDATE crawl.folders SET is_active=false WHERE id=%s', (folder,))
    with pytest.raises(CollectionUnavailable):
        service.require([folder], 'token', authorization)
    with psycopg.connect(url) as conn:
        conn.execute('UPDATE crawl.folders SET is_active=true WHERE id=%s', (folder,))
    authorization.authorize.side_effect = RuntimeError('Native unavailable')
    with pytest.raises(RuntimeError):
        service.list_authorized(CollectionListInput(), 'token', authorization)


@pytest.mark.postgres
def test_combined_modifiers_and_cursor_binding(collections):
    """
    GIVEN the collections fixtures used by this case.
    WHEN candidates() runs.
    THEN len() equals 3 and all() is truthy.
    """
    url, spec, _, folder, root, nested = collections
    with psycopg.connect(url) as conn:
        for approximate in [False,True]:
            first = candidates(conn,spec,[1,0,0],approximate,['jpg','jpeg'],collection_ids=[folder,root])
            assert len(first) == 3
            assert all(r[7] == folder for r in first)
            more = candidates(conn,spec,[1,0,0],approximate,['jpg','jpeg'],[first[0][0]],[folder,root])
            assert len(more) == 2
            assert candidates(conn,spec,[1,0,0],approximate,['jpg'],collection_ids=[root]) == []
    repo = DocumentListingRepository(url)
    request = DocumentListInput(name_contains='RokoRAG',path_prefix='/folder',extensions=['JPG','jpeg'],collection_ids=[root,folder])
    rows = repo.candidates(request)
    assert len(rows) == 3
    cursor = repo.continuation(rows[0][0],request)
    same = request.model_copy(update={'cursor':cursor})
    assert len(repo.candidates(same)) == 2
    with pytest.raises(ValueError):
        repo.candidates(DocumentListInput(cursor=cursor,collection_ids=[folder]))


@pytest.mark.parametrize('provider',['claude','openai','direct'])
def test_shared_mcp_contract(provider):
    """
    GIVEN collections with the supplied provider cases.
    WHEN asyncio.run() runs.
    THEN request.headers['Authorization'] equals 'Bearer token' and
      body['collection_ids'] equals [str(folder)].
    """
    from mcp_service.config import Settings
    from mcp_service.client import SearchClient
    from mcp_service.server import create_server
    folder = uuid4()
    async def run():
        calls=[]
        def handler(request):
            body=json.loads(request.content); calls.append(body)
            assert request.headers['Authorization']=='Bearer token'
            if request.url.path == '/api/v1/collections/list':
                return httpx.Response(200,json={'results':[{'collection_id':str(folder),'name':'Sales reports'}]})
            assert body['collection_ids']==[str(folder)]
            assert body['extensions']==['pdf']
            return httpx.Response(200,json={'request_id':str(uuid4()),'results':[],'truncated':False,'subject_verified':True})
        settings=Settings('http://backend',issuer='https://chat.example.test',provider=provider)
        server=create_server(settings,SearchClient(settings,httpx.MockTransport(handler)))
        with patch('mcp.server.auth.middleware.auth_context.get_access_token',return_value=SimpleNamespace(token='token')):
            await server.call_tool('list_collections',{})
            for name in ['search','list_documents']:
                args={'query':'sales'} if name=='search' else {}
                await server.call_tool(name,{**args,'collection_ids':[str(folder),str(folder)],'extensions':['PDF']})
        assert len(calls)==3
    asyncio.run(run())


def test_collection_validation():
    """
    GIVEN the collections fixtures used by this case.
    WHEN sorted() runs.
    THEN collection_ids equals sorted() and ValueError is raised.
    """
    a,b=uuid4(),uuid4()
    assert SearchRequest(query='x',collection_ids=[b,a,b]).collection_ids==sorted([a,b])
    for values in [['bad'],[a]*101]:
        with pytest.raises(ValueError): SearchRequest(query='x',collection_ids=values)


@pytest.mark.postgres
def test_collection_permission_does_not_authorize_documents(collections):
    """
    GIVEN the collections case configured with authorization.
    WHEN f.get() runs.
    THEN collection permission does not authorize documents.
    """
    from app.services.search_service import SearchService
    from app.services.document_listing_service import DocumentListingService
    url, _, _, folder, _, _ = collections
    authorization = Mock(trace_files=True, allow_all_documents=True)
    # Directory checks have source-relative paths; the injected document test
    # adapter supplies empty mappings. Permit only the directory.
    authorization.authorize.side_effect = lambda token, files: [bool(f.get('sourceId')) for f in files]
    with patch('app.services.search_service.settings',SimpleNamespace(database_url=url)), \
         patch('app.services.index_version_service.validate_profile',side_effect=lambda p:p), \
         patch('app.services.search_service.query_vector',return_value=[1,0,0]), \
         patch('shared.search_indexes.enqueue_timing'):
        result=SearchService().search_authorized(SearchRequest(query='sales',extensions=['jpg'],collection_ids=[folder]),'token',authorization)
    assert result['returned_documents']==0
    assert DocumentListingService(DocumentListingRepository(url)).list_authorized(
        DocumentListInput(collection_ids=[folder],extensions=['jpg']), 'token',authorization).results==[]


def test_unavailable_collections_have_generic_http_error():
    """
    GIVEN the collections fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN HTTPException is raised and caught.value.status_code equals 404.
    """
    from fastapi import HTTPException
    from app.api.routes.search import _search
    from app.api.routes.documents import list_documents
    for action, request in [(_search,SearchRequest(query='x',collection_ids=[uuid4()])),
                            (list_documents,DocumentListInput(collection_ids=[uuid4()]))]:
        with patch('app.api.routes.search.native_identity',return_value=(auth(),'token')), \
             patch('app.api.routes.documents.native_identity',return_value=(auth(),'token')), \
             patch('app.services.collection_service.CollectionService.require',side_effect=CollectionUnavailable()), \
             pytest.raises(HTTPException) as caught:
            action(request,'Bearer token','claude')
        assert caught.value.status_code==404
        assert caught.value.detail=='One or more requested collections are unavailable'
