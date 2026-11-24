# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Indexed cosine retrieval with exact fallback and Native authorization."""
import json
import math
from uuid import uuid4
from urllib.request import Request, urlopen
import psycopg
from app.core.config import settings
from app.services.pipeline_steps import _resolve_embedding_profile
from app.services.embedding_service import EmbeddingService
from shared.embedding_space import embedding_space
from app.services.embedding_preparation import resolve_preparation
from shared.embedding_policy import EmbeddingInputTooLong
from urllib.error import HTTPError
from shared import search_trace
from app.services.search_selection import assemble_results


class SearchNotReady(Exception):
    pass


def query_vector(query, profile):
    if profile['route_type'] == 'local_fastembed':
        request_id = search_trace.request_id() or str(uuid4())
        request = Request(settings.fastembed_url.rstrip('/') + '/embed',
            data=json.dumps({'model_name': profile['model_reference'], 'texts': [query],
                'dimensions': profile['vector_dimensions'], 'input_type': 'query',
                'preparation_id': profile.get('preparation', {}).get('preparation_id'),
                'context': {'embedding_request_id': request_id, 'generation_id': request_id,
                            'file_path': 'search', 'chunk_index': 0}}).encode(),
            headers={'Content-Type': 'application/json'}, method='POST')
        try:
            with urlopen(request, timeout=15) as response:
                vectors = json.load(response)['embeddings']
        except HTTPError as error:
            if error.code == 400 and error.headers.get('X-ROKORAG-Embedding-Input') == 'too-long':
                raise EmbeddingInputTooLong('The search query cannot be embedded. Shorten it and try again.') from error
            raise
        if len(vectors) != 1:
            raise SearchNotReady('Invalid query embedding response')
        vector = vectors[0]
    elif profile['route_type'] == 'cloud_bifrost':
        vector = EmbeddingService().embed_cloud(query, profile['model_reference'], profile['vector_dimensions'],
                                               input_type='query', chunk_chars=profile.get('chunk_chars'), chunk_target_tokens=profile.get('chunk_target_tokens', 400))
    else:
        raise SearchNotReady('Unsupported embedding route')
    if len(vector) != profile['vector_dimensions'] or not all(math.isfinite(v) for v in vector) or not any(vector):
        raise SearchNotReady('Invalid query embedding response')
    return vector


class SearchService:
    def search_authorized(self, request, token, authorization):
        import time
        from shared.search_indexes import enqueue_timing
        started = time.monotonic()
        timing = dict(request_id=search_trace.request_id() or str(uuid4()), mode='exact', reason='',
                      embedding_ms=0., database_ms=0., authorization_ms=0., total_ms=0., succeeded=False)
        try:
            result = self._search(request, token, authorization, timing)
            timing['succeeded'] = True
            return result
        finally:
            timing['total_ms'] = (time.monotonic() - started) * 1000
            enqueue_timing(settings.database_url, timing)

    def _search(self, request, token, authorization, timing):
        from app.services.collection_service import CollectionService
        CollectionService(settings.database_url).require(request.collection_ids, token, authorization)
        import time
        from shared.search_indexes import vector_spec, available
        from app.services.search_candidates import candidates
        from app.services.index_version_service import validate_profile, IndexVersionError
        from app.services.native_file_service import split_native_path
        checked = {}
        with psycopg.connect(settings.database_url, connect_timeout=5) as connection:
            connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            connection.execute("SET LOCAL statement_timeout = '15s'")
            version = connection.execute("SELECT id,profile FROM indexing.index_versions WHERE role='active'").fetchone()
            if not version:
                raise SearchNotReady('No searchable index is ready.')
            try:
                profile = validate_profile(version[1])
            except IndexVersionError as error:
                raise SearchNotReady(str(error)) from error
            spec = vector_spec(version[0], profile)
            search_trace.emit('search.embedding', model=profile['model_reference'],
                              route=profile.get('route_type'), dimensions=profile['vector_dimensions'],
                              preparation=profile.get('preparation'), embedding_space=embedding_space(profile))
            approximate, timing['reason'] = available(connection, spec)
            timing['mode'] = 'hnsw' if approximate else 'exact'
            start = time.monotonic()
            try:
                vector = query_vector(request.query, profile)
            finally:
                timing['embedding_ms'] = (time.monotonic() - start) * 1000
            search_trace.emit('search.embedding_complete', dimensions=len(vector))
            for attempt in range(2):
                start = time.monotonic()
                try:
                    rows = candidates(connection, spec, vector, approximate, request.extensions, request.exclude_document_ids, request.collection_ids)
                finally:
                    timing['database_ms'] += (time.monotonic() - start) * 1000
                search_trace.emit('search.candidates', count=len(rows), scan_limit=1000, approximate=approximate)
                if search_trace.enabled():
                    for rank, row in enumerate(rows):
                        search_trace.emit('search.candidate', rank=rank, document_id=row[0],
                            chunk_id=row[1], chunk_index=row[2], text=row[3], content_length=len(row[3]),
                            name=row[4], path=row[5], distance=row[6], score=1 - float(row[6]),
                            eligible_for_authorization=rank < 1000)
                files, documents = [], []
                for row in rows[:1000]:
                    if row[0] in checked:
                        continue
                    checked[row[0]] = False
                    native = split_native_path(row[5])
                    if getattr(authorization, 'allow_all_documents', False) is True:
                        files.append({})
                        documents.append(row[0])
                    elif native:
                        files.append({'sourceId': native[0], 'path': native[1]})
                        documents.append(row[0])
                if files:
                    start = time.monotonic()
                    try:
                        search_trace.emit('search.authorization_mapping', document_ids=documents)
                        decisions = authorization.authorize(token, files)
                        search_trace.emit('search.authorization_decisions', decisions=decisions)
                        if len(decisions) != len(files) or any(type(value) is not bool for value in decisions):
                            raise SearchNotReady('Native authorization returned invalid decisions')
                        checked.update(zip(documents, decisions, strict=True))
                    finally:
                        timing['authorization_ms'] += (time.monotonic() - start) * 1000
                accepted = [row for row in rows[:1000] if checked[row[0]]]
                result = assemble_results(accepted, request.limit, request.max_tokens, request.max_excerpts_per_document)
                if approximate and len(result['results']) < request.limit and 'token_budget' not in result['limiting_reasons']:
                    approximate = False
                    timing.update(mode='hnsw_then_exact', reason='insufficient_authorized_results')
                    continue
                break
            start = time.monotonic()
            try:
                authorization.validate(token)
            finally:
                timing['authorization_ms'] += (time.monotonic() - start) * 1000
        result['request_id'] = timing['request_id']
        result['subject_verified'] = True
        result['truncated'] |= len(rows) > 1000
        if len(rows) > 1000:
            result['limiting_reasons'].append('candidate_limit')
        return result
