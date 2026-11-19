# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import os
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import grpc
import httpx

from shared import search_trace
from app.services.chat_authorization import ChatAuthorization, ChatAuthenticationError
from app.services.search_service import SearchService
from app.schemas.search import SearchRequest
from mcp_service.client import SearchClient
from mcp_service.config import Settings


def events(captured):
    return [json.loads(record.getMessage().split('SEARCH_TRACE ', 1)[1])
            for record in captured.records]


@patch.dict(os.environ, {'ROKORAG_SEARCH_TRACE': 'true'})
class TraceTests(unittest.TestCase):
    def test_long_content_round_trips_and_context_resets(self):
        """
        GIVEN the search trace case configured with text.
        WHEN str() runs.
        THEN len() is greater than 1 and all() is true.
        """
        text = ('\nquoted "text" α' * 2000)
        identifier = str(uuid4())
        with self.assertLogs('rokorag.search_trace') as captured:
            with search_trace.scope('claude', identifier):
                search_trace.emit('candidate', text=text)
        records = events(captured)
        self.assertGreater(len(records), 1)
        self.assertTrue(all(r['request_id'] == identifier for r in records))
        self.assertEqual(json.loads(''.join(r['payload'] for r in records))['text'], text)
        self.assertIsNone(search_trace.request_id())
        with search_trace.scope('openai', 'untrusted\nheader') as identifier:
            UUID(identifier)

    def test_disabled_trace_does_not_log(self):
        """
        GIVEN the search trace fixtures used by this case.
        WHEN search_trace.emit() runs.
        THEN disabled trace does not log.
        """
        with patch.dict(os.environ, {'ROKORAG_SEARCH_TRACE': 'false'}), \
                self.assertNoLogs('rokorag.search_trace'):
            search_trace.emit('candidate', text='private')

    def test_grpc_status_and_details_survive_without_token(self):
        """
        GIVEN the search trace case configured with error and stub.
        WHEN search_trace.scope() runs.
        THEN ChatAuthenticationError is raised and 'INVALID_ARGUMENT' appears in output.
        """
        error = grpc.RpcError()
        error.code = lambda: grpc.StatusCode.INVALID_ARGUMENT
        error.details = lambda: 'Use a source-relative path or . for the root.'
        stub = MagicMock()
        stub.AuthorizeChatBatch.side_effect = error
        auth = ChatAuthorization(client=MagicMock(), authorization_stub=stub)
        auth.validated = True
        with self.assertLogs('rokorag.search_trace') as captured, search_trace.scope('openai'):
            with self.assertRaises(ChatAuthenticationError):
                auth.authorize('secret-test-bearer', [{'sourceId': str(uuid4()), 'path': 'a.pdf'}])
        output = '\n'.join(captured.output)
        self.assertIn('INVALID_ARGUMENT', output)
        self.assertIn(error.details(), output)
        self.assertNotIn('secret-test-bearer', output)

    def test_candidates_logged_before_authorization_failure(self):
        """
        GIVEN the search trace case configured with row and profile.
        WHEN search_trace.scope() runs.
        THEN ChatAuthenticationError is raised and
          json.loads(candidate['payload'])['text'] equals 'SYP-3'.
        """
        row = (uuid4(), uuid4(), 0, 'SYP-3', 'paper.pdf',
               '/data/rokorag/sources/native/' + str(uuid4()) + '/paper.pdf', .2)
        profile = {'route_type': 'local_fastembed', 'model_reference': 'test', 'vector_dimensions': 3, 'chunk_target_tokens': 400}
        auth = MagicMock()
        auth.authorize.side_effect = ChatAuthenticationError()
        with patch('app.services.index_version_service.validate_profile', return_value=profile), \
                patch('shared.search_indexes.available', return_value=(False, 'test')), \
                patch('shared.search_indexes.enqueue_timing'), \
                patch('app.services.search_candidates.candidates', return_value=[row]), \
                patch('app.services.search_service.query_vector', return_value=[1, 0, 0]), \
                patch('app.services.search_service.psycopg.connect') as connect, \
                self.assertLogs('rokorag.search_trace') as captured, search_trace.scope('openai'):
            connect.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = (uuid4(), profile)
            with self.assertRaises(ChatAuthenticationError):
                SearchService().search_authorized(SearchRequest(query='kinetochore'), 'secret', auth)
        candidate = next(r for r in events(captured) if r['event'] == 'search.candidate')
        self.assertEqual(json.loads(candidate['payload'])['text'], 'SYP-3')


class ClientTraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_backend_trace_header_and_api_response_correlation(self):
        """
        GIVEN the search trace case configured with identifier.
        WHEN httpx.Response() runs.
        THEN request.headers['X-RokoRAG-Search-Trace'] equals identifier and str()
          equals identifier.
        """
        from app.api.routes.search import search
        identifier = str(uuid4())
        result = {'request_id': identifier, 'results': [], 'truncated': False, 'subject_verified': True}

        def handler(request):
            self.assertEqual(request.headers['X-RokoRAG-Search-Trace'], identifier)
            with patch('app.api.routes.search._search', return_value=result):
                body = search(SearchRequest(**json.loads(request.content)),
                              request.headers['Authorization'], 'claude',
                              request.headers['X-RokoRAG-Search-Trace'])
            return httpx.Response(200, json=body)

        client = SearchClient(Settings('http://rokorag', issuer='https://example.test', provider='claude'),
                              httpx.MockTransport(handler))
        with patch.dict(os.environ, {'ROKORAG_SEARCH_TRACE': 'true'}), \
                self.assertLogs('rokorag.search_trace') as captured, search_trace.scope('claude', identifier):
            response = await client.search('kinetochore', token='secret-test-bearer')
            self.assertEqual(str(response.request_id), identifier)
        self.assertTrue(all(r['request_id'] == identifier for r in events(captured)))
        self.assertNotIn('secret-test-bearer', '\n'.join(captured.output))


if __name__ == '__main__':
    unittest.main()
