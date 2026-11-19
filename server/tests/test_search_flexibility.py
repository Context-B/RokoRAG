from uuid import uuid4
import pytest
import psycopg
from app.schemas.search import SearchRequest
from app.services.search_selection import assemble_results
from app.services.search_candidates import candidates
from shared.embedding_chunk_target import reference_chunker
from tests.test_document_extensions import database
from unittest.mock import Mock, patch
from types import SimpleNamespace


def row(document, text, distance=.1):
    return (document, uuid4(), 0, text, 'test.txt', '/test.txt', distance)


def test_document_rounds_caps_and_counts():
    """
    GIVEN the search flexibility fixtures used by this case.
    WHEN map() runs.
    THEN document rounds caps and counts.
    """
    a, b, c = uuid4(), uuid4(), uuid4()
    rows = [row(a, str(i)) for i in range(5)] + [row(b, 'b'), row(c, 'c')]
    result = assemble_results(rows, 50)
    assert [r['document_id'] for r in result['results']] == list(map(str, [a,b,c,a]))
    assert result['returned_documents'] == 3
    assert result['returned_excerpts'] == 4
    assert result['limiting_reasons'] == ['per_document_cap']
    assert len(assemble_results(rows, 50, max_excerpts_per_document=50)['results']) == 7
    assert 'excerpt_limit' in assemble_results(rows, 1)['limiting_reasons']


def test_unicode_budget_and_deduplication():
    """
    GIVEN the search flexibility case configured with text and hit.
    WHEN text.startswith() runs.
    THEN text.startswith() is truthy and hit['shortened'] is truthy.
    """
    text = '😀 café 日本語\n' * 2000
    result = assemble_results([row(uuid4(), text)] * 2, 50, max_tokens=1001)
    hit = result['results'][0]
    assert text.startswith(hit['text'])
    assert hit['shortened']
    assert result['text_tokens'] == reference_chunker().tokenizer.count(hit['text']) <= 1001
    assert result['limiting_reasons'] == ['token_budget']
    assert result['returned_excerpts'] == 1


@pytest.mark.parametrize('kwargs', [{'max_tokens':999}, {'max_tokens':32001}, {'max_tokens':True},
    {'max_excerpts_per_document':0}, {'max_excerpts_per_document':51},
    {'exclude_document_ids':['not-a-uuid']}, {'exclude_document_ids':[str(uuid4())]*1001}])
def test_validation(kwargs):
    """
    GIVEN search flexibility with the supplied kwargs cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    with pytest.raises(ValueError):
        SearchRequest(query='test', **kwargs)


def test_defaults_and_exclusion_deduplication():
    """
    GIVEN the search flexibility case configured with doc.
    WHEN str() runs.
    THEN request.exclude_document_ids equals [doc] and the expected value equals (10,
      8000, 2).
    """
    doc = uuid4()
    request = SearchRequest(query='test', exclude_document_ids=[doc, str(doc)])
    assert request.exclude_document_ids == [doc]
    assert (request.limit, request.max_tokens, request.max_excerpts_per_document) == (10,8000,2)


def test_fifty_results_survive_public_and_backend_contracts():
    """
    GIVEN the search flexibility fixtures used by this case.
    WHEN assemble_results() runs.
    THEN len(public.results) == public.returned_documents == 50 is truthy and
      public.limiting_reasons equals ['excerpt_limit'].
    """
    from mcp_service.client import SearchResult
    from shared.source_documents import PublicSearchResult
    result = assemble_results([row(uuid4(), f'evidence {i}') for i in range(60)], 50)
    public = PublicSearchResult.model_validate(SearchResult.model_validate(result).model_dump())
    assert len(public.results) == public.returned_documents == 50
    assert public.limiting_reasons == ['excerpt_limit']
    assert 'path' not in public.results[0].source.model_dump()


@pytest.mark.postgres
def test_postgres_search_further_and_exclusions_before_limits(database):
    """
    GIVEN the search flexibility fixtures used by this case.
    WHEN candidates() runs.
    THEN PostgreSQL search further and exclusions before limits.
    """
    url, spec = database
    with psycopg.connect(url) as conn:
        for approximate in [False, True]:
            first = candidates(conn, spec, [1,0,0], approximate, ['jpg','jpeg'])
            excluded = [r[0] for r in first[:2]]
            following = candidates(conn, spec, [1,0,0], approximate, ['jpg','jpeg'], excluded)
            assert len(following) == 1
            assert not set(excluded) & {r[0] for r in following}
        excluded = [r[0] for r in candidates(conn, spec, [1,0,0], False)[:1000]]
        remaining = candidates(conn, spec, [1,0,0], False, exclude_document_ids=excluded)
        assert len(remaining) == 206
        assert not set(excluded) & {r[0] for r in remaining}


@pytest.mark.parametrize('denied', [False, True])
@pytest.mark.postgres
def test_budget_stops_fallback_and_denials_keep_exclusions(database, denied):
    """
    GIVEN search flexibility with the supplied denied cases.
    WHEN SearchService().search_authorized() runs.
    THEN budget stops fallback and denials keep exclusions.
    """
    from app.services.search_service import SearchService
    url, _ = database
    excluded = uuid4()
    auth = Mock(allow_all_documents=True)
    auth.authorize.side_effect = lambda token, files: [not denied] * len(files)
    rows = [row(uuid4(), '😀 日本語 ' * 2000)]
    with patch('app.services.search_service.settings', SimpleNamespace(database_url=url)), \
         patch('app.services.index_version_service.validate_profile', side_effect=lambda p:p), \
         patch('shared.search_indexes.available', return_value=(True,'')), \
         patch('shared.search_indexes.enqueue_timing'), \
         patch('app.services.search_service.query_vector', return_value=[1,0,0]), \
         patch('app.services.search_candidates.candidates', return_value=rows) as fetch:
        result = SearchService().search_authorized(SearchRequest(query='test', max_tokens=1000,
            exclude_document_ids=[excluded]), 'token', auth)
    assert fetch.call_count == (2 if denied else 1)
    assert all(call.args[5] == [excluded] for call in fetch.call_args_list)
    assert result['returned_documents'] == (0 if denied else 1)
    assert result['returned_excerpts'] == (0 if denied else 1)
    auth.validate.assert_called_once_with('token')
