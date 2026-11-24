# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock
from uuid import uuid4
from fastapi import HTTPException
from pydantic import ValidationError
from app.api.routes.search import search
from app.schemas.search import SearchRequest
from app.services.search_service import assemble_results, SearchService, SearchNotReady
from shared.embedding_space import embedding_space

SID = 'S-1-5-21-1-2-3-1001'  # Synthetic test identity.


class SearchTests(unittest.TestCase):
    def setUp(self):
        timing = patch('shared.search_indexes.enqueue_timing')
        timing.start()
        self.addCleanup(timing.stop)
        resolver = patch('app.services.index_version_service.validate_profile', side_effect=lambda p:p)
        resolver.start()
        self.addCleanup(resolver.stop)

    def test_api_images_include_generated_native_clients(self):
        """
        GIVEN the search case configured with root.
        WHEN (root / 'deployment' / name).read_text() runs.
        THEN 'COPY rokorag ./rokorag' appears in dockerfile.
        """
        root = Path(__file__).parents[1]
        for name in ('Dockerfile.app', 'Dockerfile.app.dev'):
            with self.subTest(name=name):
                dockerfile = (root / 'deployment' / name).read_text()
                self.assertIn('COPY rokorag ./rokorag', dockerfile)

    def test_environment_cannot_bypass_document_authorization(self):
        """
        GIVEN the search case configured with client and stub.
        WHEN auth.validate() runs.
        THEN environment cannot bypass document authorization.
        """
        from app.services.chat_authorization import ChatAuthorization, ChatAuthenticationError
        client = MagicMock()
        client.request.return_value = {'active': True}
        from rokorag.native.v1 import file_authorization_pb2 as pb
        stub = MagicMock()
        stub.AuthorizeChatBatch.return_value = pb.AuthorizeBatchResponse(decisions=[
            pb.AuthorizationDecision(item_id='0', result=pb.AUTHORIZATION_RESULT_DENY)])
        with patch.dict(os.environ, {'MCP_DOCUMENT_AUTHZ_STUB': 'true'}):
            auth = ChatAuthorization(client, stub)
        auth.validate('token')
        self.assertEqual(auth.authorize('token', [{'sourceId': str(uuid4()), 'path': 'file.txt'}]), [False])
        client.request.assert_called_once_with('POST', '/chat/validate', {'token': 'token'})
        self.assertFalse(auth.allow_all_documents)

    def test_document_stub_disabled_uses_native_decisions(self):
        """
        GIVEN the search case configured with client and stub.
        WHEN auth.validate() runs.
        THEN document stub disabled uses native decisions.
        """
        from app.services.chat_authorization import ChatAuthorization
        from rokorag.native.v1 import file_authorization_pb2
        client = MagicMock()
        client.request.return_value = {'active': True}
        stub = MagicMock()
        stub.AuthorizeChatBatch.return_value = file_authorization_pb2.AuthorizeBatchResponse(decisions=[
            file_authorization_pb2.AuthorizationDecision(
                item_id='0', result=file_authorization_pb2.AUTHORIZATION_RESULT_DENY,
                reason='READ_DENIED')])
        with patch.dict(os.environ, {'MCP_DOCUMENT_AUTHZ_STUB': 'false'}):
            auth = ChatAuthorization(client, stub)
        source = str(uuid4())
        files = [{'sourceId': source, 'path': 'file.txt'}]
        auth.validate('token')
        self.assertEqual(auth.authorize('token', files), [False])
        request = stub.AuthorizeChatBatch.call_args.args[0]
        self.assertEqual(request.provider, 'openai')
        self.assertEqual(request.items[0].item_id, '0')
        self.assertEqual(request.items[0].path.source_id, source)
        self.assertEqual(request.items[0].path.value, 'file.txt')
        self.assertEqual(request.items[0].requested_access, 'read')

    def request(self, **values):
        return SearchRequest(query='refund policy', **values)

    def test_scope_cannot_be_supplied_by_caller(self):
        """
        GIVEN the search fixtures used by this case.
        WHEN self.request() runs.
        THEN scope cannot be supplied by caller.
        """
        with self.assertRaises(ValidationError):
            self.request(folder_id=str(uuid4()))
        with self.assertRaises(ValidationError):
            self.request(subject={'type':'windows_sid','sid':SID})
        for mode in ['development', 'disabled', 'entra']:
            with patch.dict(os.environ, {'MCP_AUTH_MODE':mode}), self.assertRaises(HTTPException) as caught:
                search(self.request(), 'Bearer test-token')
            self.assertEqual(caught.exception.status_code, 503)

    def test_request_limits(self):
        """
        GIVEN the search fixtures used by this case.
        WHEN self.request() runs.
        THEN request limits.
        """
        for limit in [0,51,True]:
            with self.assertRaises(ValidationError):self.request(limit=limit)
        with self.assertRaises(ValidationError):
            SearchRequest(query=' ',subject={'type':'windows_sid','sid':SID})

    def test_bounds_and_deduplication(self):
        """
        GIVEN the search case configured with a and b.
        WHEN assemble_results() runs.
        THEN len() equals 2 and result['text_tokens'] is at most 3000.
        """
        a=(uuid4(),uuid4(),0,'A'*20000,'a.txt','source/a.txt',0.1)
        b=(uuid4(),uuid4(),1,'B'*20000,'a.txt','source/a.txt',0.2)
        result=assemble_results([a,a,b],10,max_tokens=3000)
        self.assertEqual(len(result['results']),2)
        self.assertLessEqual(result['text_tokens'],3000)
        self.assertTrue(result['results'][-1]['shortened'])
        self.assertTrue(result['truncated'])
        self.assertFalse(result['subject_verified'])
        self.assertEqual(assemble_results([],10)['results'],[])

    def test_profile_identity_distinguishes_equal_dimension_models(self):
        """
        GIVEN the search case configured with a.
        WHEN embedding_space() runs.
        THEN embedding_space() differs from embedding_space().
        """
        a={'route_type':'local_fastembed','model_reference':'a','vector_dimensions':3}
        self.assertNotEqual(embedding_space(a),embedding_space({**a,'model_reference':'b'}))

    def test_profile_identity_is_route_independent_but_dimension_specific(self):
        """
        GIVEN the search case configured with profile.
        WHEN embedding_space() runs.
        THEN profile identity is route independent but dimension specific.
        """
        profile={'model_reference':'a','vector_dimensions':3}
        expected=embedding_space(profile)
        for route in ('local_fastembed','cloud_bifrost'):
            self.assertEqual(expected,embedding_space({**profile,'route_type':route}))
        self.assertNotEqual(expected,embedding_space({**profile,'vector_dimensions':4}))

    def test_dependency_errors_are_sanitized(self):
        """
        GIVEN the search fixtures used by this case.
        WHEN self.request() runs.
        THEN dependency errors are sanitized.
        """
        with patch('app.api.routes.search.native_identity', return_value=(MagicMock(), 'token')), patch('app.api.routes.search.SearchService') as service:
            service.return_value.search_authorized.side_effect=RuntimeError('sensitive provider response')
            with self.assertLogs('app.api.routes.search', level='ERROR') as logs, \
                    self.assertRaises(HTTPException) as caught:
                search(self.request(), 'Bearer token')
        self.assertEqual(caught.exception.status_code,503)
        self.assertNotIn('sensitive',caught.exception.detail)
        diagnostic = '\n'.join(logs.output)
        self.assertIn('RuntimeError', diagnostic)
        self.assertIn(' at ', diagnostic)
        self.assertNotIn('sensitive provider response', diagnostic)

    def test_native_rejects_missing_token_even_with_old_development_flags(self):
        """
        GIVEN search with old development flags.
        WHEN self.request() runs.
        THEN native rejects missing token even with old development flags.
        """
        with patch.dict(os.environ, {'MCP_DOCUMENT_AUTHZ_STUB':'true', 'ROKORAG_SEARCH_DEV_MODE':'1','ROKORAG_SEARCH_TEST_FOLDER_ID':str(uuid4())}, clear=True):
            with self.assertRaises(HTTPException) as caught:
                search(self.request(), '')
            self.assertEqual(caught.exception.status_code, 401)

    def test_native_filters_before_result_assembly_and_rechecks_session(self):
        """
        GIVEN the search case configured with profile and source.
        WHEN SearchService().search_authorized() runs.
        THEN [r['text'] for r in result['results']] equals ['permitted'] and
          result['subject_verified'] is true.
        """
        profile={'route_type':'local_fastembed','model_reference':'a','vector_dimensions':3}
        source = str(uuid4())
        rows = [(uuid4(), uuid4(), 0, 'private', 'denied.txt', 'denied', .1),
                (uuid4(), uuid4(), 0, 'permitted', 'allowed.txt', 'allowed', .2)]
        auth = MagicMock()
        auth.authorize.return_value = [False, True]
        with patch('app.services.search_service._resolve_embedding_profile',return_value=profile), patch('app.services.search_service.query_vector',return_value=[1,0,0]), patch('app.services.search_service.psycopg.connect') as connect, patch('app.services.native_file_service.split_native_path', side_effect=lambda path: (source,path)):
            connect.return_value.__enter__.return_value.execute.return_value.fetchall.return_value=rows
            connect.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = (uuid4(), profile)
            result=SearchService().search_authorized(SearchRequest(query='hello'), 'opaque', auth)
            self.assertEqual([r['text'] for r in result['results']], ['permitted'])
            self.assertTrue(result['subject_verified'])
            queries = [str(call.args[0]) for call in connect.return_value.__enter__.return_value.execute.call_args_list]
            self.assertTrue(any('f.is_active=true' in query for query in queries))
            self.assertFalse(any('d.folder_id=%s' in query for query in queries))
            auth.validate.assert_called_once_with('opaque')
            auth.authorize.return_value = [False, True]
            auth.validate.side_effect = RuntimeError('revoked')
            with self.assertRaises(RuntimeError):
                SearchService().search_authorized(SearchRequest(query='hello'), 'opaque', auth)
