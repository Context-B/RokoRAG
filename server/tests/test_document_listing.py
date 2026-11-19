# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import hashlib
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.routes.documents import router
from app.services.chat_authorization import ChatAuthorization, ChatAuthenticationError
from app.services.document_listing_service import (
    DocumentListingRepository, DocumentListingService, InvalidListingCursor, literal_like,
)
from app.services.native_storage_service import NativeStorageError
from mcp_service.client import SearchClient, SearchBackendError
from mcp_service.config import Settings
from mcp_service.server import create_server
from shared.document_listing import DocumentListInput, DocumentListResult

ROOT = '/data/rokorag/sources/native/' + str(uuid4())


def rows(count):
    return [(UUID(int=i + 1), 'same.txt', ROOT + f'/folder/{i}.txt', False) for i in range(count)]


class ListingTests(unittest.TestCase):
    def setUp(self):
        self.repo = MagicMock()
        self.repo.continuation.return_value = 'x' * 43
        self.auth = MagicMock(allow_all_documents=False)
        self.service = DocumentListingService(self.repo)

    def test_mixed_permissions_only_emit_allowed_metadata(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN self.service.list_authorized() runs.
        THEN [r.document_id for r in result.results] equals [UUID(int=2)] and set()
          equals the expected value.
        """
        self.repo.candidates.return_value = rows(3)
        self.auth.authorize.return_value = [False, True, False]
        result = self.service.list_authorized(DocumentListInput(), 'token', self.auth)
        self.assertEqual([r.document_id for r in result.results], [UUID(int=2)])
        self.assertEqual(set(result.results[0].model_dump()), {'document_id', 'name', 'path', 'ocr_requested', 'source_url', 'collection_id'})
        self.assertFalse(result.results[0].ocr_requested)
        self.assertIsNone(result.next_cursor)
        self.auth.validate.assert_called_once_with('token')

    def test_page_limit_resumes_after_last_returned_document_without_skipping(self):
        """
        GIVEN the document listing case configured with request.
        WHEN self.service.list_authorized() runs.
        THEN self.repo.continuation receives the expected call and [r.document_id for r
          in first.results + second.results] equals [UUID(int=2), UUID(int=3)].
        """
        self.repo.candidates.return_value = rows(3)
        self.auth.authorize.return_value = [False, True, True]
        request = DocumentListInput(limit=1)
        first = self.service.list_authorized(request, 'token', self.auth)
        self.repo.continuation.assert_called_once_with(UUID(int=2), request)
        self.repo.candidates.return_value = rows(3)[2:]
        self.auth.authorize.return_value = [True]
        second = self.service.list_authorized(DocumentListInput(limit=1, cursor=first.next_cursor), 'token', self.auth)
        self.assertEqual([r.document_id for r in first.results + second.results], [UUID(int=2), UUID(int=3)])
        self.assertIsNone(second.next_cursor)

    def test_denied_only_page_can_continue_and_scan_is_bounded(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN self.service.list_authorized() runs.
        THEN denied only page can continue and scan is bounded.
        """
        self.repo.candidates.return_value = rows(1001)
        self.auth.authorize.return_value = [False] * 1000
        result = self.service.list_authorized(DocumentListInput(), 'token', self.auth)
        self.assertEqual(result.results, [])
        self.assertEqual(result.next_cursor, 'x' * 43)
        self.assertEqual(len(self.auth.authorize.call_args.args[1]), 1000)
        self.assertEqual(self.repo.continuation.call_args.args[0], UUID(int=1000))

    def test_empty_corpus_and_unsupported_paths(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN self.service.list_authorized() runs.
        THEN result.results equals [] and result.next_cursor is absent.
        """
        for candidates in [[], [(uuid4(), 'hidden.txt', '/unregistered/hidden.txt', None)]]:
            self.repo.candidates.return_value = candidates
            result = self.service.list_authorized(DocumentListInput(), 'token', self.auth)
            self.assertEqual(result.results, [])
            self.assertIsNone(result.next_cursor)
        self.auth.authorize.assert_not_called()

    def test_invalid_decisions_and_final_revocation_fail_closed(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN rows() runs.
        THEN RuntimeError is raised and ChatAuthenticationError is raised.
        """
        self.repo.candidates.return_value = rows(2)
        for decisions in [[], [True], [1, True]]:
            self.auth.authorize.return_value = decisions
            with self.assertRaises(RuntimeError):
                self.service.list_authorized(DocumentListInput(), 'token', self.auth)
        self.auth.authorize.return_value = [True, True]
        self.auth.validate.side_effect = ChatAuthenticationError()
        with self.assertRaises(ChatAuthenticationError):
            self.service.list_authorized(DocumentListInput(limit=1), 'token', self.auth)
        self.repo.continuation.assert_not_called()

    def test_explicit_development_bypass_still_revalidates(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN self.service.list_authorized() runs.
        THEN len() equals 1 and self.auth.validate receives the expected call.
        """
        self.repo.candidates.return_value = [(uuid4(), 'file.txt', '/non-native/file.txt', None)]
        self.auth.allow_all_documents = True
        self.auth.authorize.return_value = [True]
        self.assertEqual(len(self.service.list_authorized(DocumentListInput(), 'token', self.auth).results), 1)
        self.auth.validate.assert_called_once()

    def test_input_validation_and_normalization(self):
        """
        GIVEN the document listing case configured with request.
        WHEN literal_like() runs.
        THEN request.name_contains equals 'report%_!' and request.path_prefix equals
          ROOT.lower() + '/folder'.
        """
        request = DocumentListInput(name_contains=' REPORT%_! ', path_prefix=ROOT + '/Folder/')
        self.assertEqual(request.name_contains, 'report%_!')
        self.assertEqual(request.path_prefix, ROOT.lower() + '/folder')
        self.assertEqual(literal_like(request.name_contains), 'report!%!_!!')
        for value in [{'limit': 0}, {'limit': 101}, {'limit': True}, {'cursor': 'bad'},
                      {'path_prefix': '/a/../b'}, {'name_contains': '\x00'}, {'sid': 'injected'}]:
            with self.assertRaises(ValidationError):
                DocumentListInput(**value)


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.repo = DocumentListingRepository('unused')
        self.connection = MagicMock()
        self.connection.__enter__.return_value = self.connection
        self.repo._connect = MagicMock(return_value=self.connection)

    def test_query_filters_completed_active_documents_without_embeddings(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN self.repo.candidates() runs.
        THEN "v.role='active'" appears in sql and 'indexing.index_documents' appears in
          sql.
        """
        self.connection.execute.return_value.fetchall.return_value = []
        self.repo.candidates(DocumentListInput(name_contains='a%_!', path_prefix='/folder'))
        sql, params = self.connection.execute.call_args.args
        self.assertIn("v.role='active'", sql)
        self.assertIn('indexing.index_documents', sql)
        self.assertIn('f.is_active=true', sql)
        self.assertNotIn('embedding', sql)
        self.assertEqual(params, (UUID(int=0), '%a!%!_!!%', '/folder/%', 1001))
        self.assertIn('ORDER BY d.id', sql)

    def test_expired_missing_and_filter_mismatched_cursors(self):
        """
        GIVEN the document listing case configured with request.
        WHEN self.repo.candidates() runs.
        THEN InvalidListingCursor is raised and
          self.connection.execute.call_args.args[1][0] equals UUID().
        """
        request = DocumentListInput(cursor='x' * 43)
        for row in [None, (uuid4(), 'different', '')]:
            self.connection.execute.return_value.fetchone.return_value = row
            with self.assertRaises(InvalidListingCursor):
                self.repo.candidates(request)
        self.connection.execute.return_value.fetchone.return_value = (UUID(int=5), '', '', [], [])
        self.repo.candidates(request)
        self.assertEqual(self.connection.execute.call_args.args[1][0], UUID(int=5))
        self.assertIn('expires_at > now()', self.connection.execute.call_args_list[-2].args[0])

    def test_continuation_stores_only_hash_and_cleans_expired_rows(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN self.repo.continuation() runs.
        THEN len() equals 43 and params equals the expected value.
        """
        token = self.repo.continuation(UUID(int=4), DocumentListInput())
        self.assertEqual(len(token), 43)
        sql, params = self.connection.execute.call_args.args
        self.assertEqual(params, (hashlib.sha256(token.encode()).hexdigest(), UUID(int=4), '', '', [], []))
        self.assertNotIn(token, str(params))
        self.assertIn('expires_at <= now()', self.connection.execute.call_args_list[0].args[0])


class ApiTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(app)
        self.environment = patch.dict(os.environ, {'MCP_AUTH_MODE': 'native_single_user'})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_authentication_errors_and_dependency_outages(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN the client sends POST /api/v1/documents/list.
        THEN status_code equals 401 and response.status_code equals status.
        """
        self.assertEqual(self.client.post('/api/v1/documents/list', json={}).status_code, 401)
        for error, status in [(ChatAuthenticationError(), 401), (NativeStorageError('private', 503), 503)]:
            with patch.object(ChatAuthorization, 'validate', side_effect=error):
                response = self.client.post('/api/v1/documents/list', json={}, headers={'Authorization': 'Bearer invalid'})
                self.assertEqual(response.status_code, status)
                self.assertNotIn('private', response.text)

    def test_both_providers_and_safe_error_handling(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN the client sends POST /api/v1/documents/list.
        THEN response.status_code equals 200 and auth.provider equals provider.
        """
        for provider in ['openai', 'claude']:
            with patch.object(ChatAuthorization, 'validate'), \
                    patch('app.api.routes.documents.DocumentListingService') as service:
                service.return_value.list_authorized.return_value = DocumentListResult(
                    request_id=uuid4(), results=[], subject_verified=True)
                response = self.client.post('/api/v1/documents/list', json={},
                    headers={'Authorization': 'Bearer token', 'X-RokoRAG-Chat-Provider': provider})
                self.assertEqual(response.status_code, 200)
                auth = service.return_value.list_authorized.call_args.args[2]
                self.assertEqual(auth.provider, provider)
                self.assertFalse(auth.trace_files)
                for failure, expected in [(NativeStorageError('private', 401), 401),
                                          (InvalidListingCursor('Invalid listing cursor'), 422),
                                          (ChatAuthenticationError(), 401)]:
                    service.return_value.list_authorized.side_effect = failure
                    response = self.client.post('/api/v1/documents/list', json={}, headers={'Authorization': 'Bearer token'})
                    self.assertEqual(response.status_code, expected)
                service.return_value.list_authorized.side_effect = RuntimeError('private path')
                with self.assertLogs('app.api.routes.documents', level='ERROR') as logs:
                    response = self.client.post('/api/v1/documents/list', json={}, headers={'Authorization': 'Bearer token'})
                self.assertEqual(response.status_code, 503)
                self.assertNotIn('private path', response.text + str(logs.output))

    def test_listing_authorization_trace_does_not_include_candidate_paths(self):
        """
        GIVEN the document listing case configured with stub.
        WHEN pb.AuthorizationDecision() runs.
        THEN listing authorization trace does not include candidate paths.
        """
        from rokorag.native.v1 import file_authorization_pb2 as pb
        stub = MagicMock()
        stub.AuthorizeChatBatch.return_value = pb.AuthorizeBatchResponse(decisions=[
            pb.AuthorizationDecision(item_id='0', result=pb.AUTHORIZATION_RESULT_DENY, reason='private-path')])
        with patch.dict(os.environ, {'MCP_DOCUMENT_AUTHZ_STUB': 'false', 'ROKORAG_SEARCH_TRACE': 'true'}):
            auth = ChatAuthorization(authorization_stub=stub)
            auth.validated = True
            auth.trace_files = False
            with self.assertLogs('rokorag.search_trace') as logs:
                self.assertEqual(auth.authorize('token', [{'sourceId': str(uuid4()), 'path': 'private-path'}]), [False])
            self.assertNotIn('private-path', str(logs.output))


class McpTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_and_invocation_for_both_providers(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN backend.list_documents() runs.
        THEN request.url.path equals '/api/v1/documents/list' and
          request.headers['Authorization'] equals 'Bearer token'.
        """
        for provider in ['openai', 'claude']:
            def handler(request):
                self.assertEqual(request.url.path, '/api/v1/documents/list')
                self.assertEqual(request.headers['Authorization'], 'Bearer token')
                self.assertEqual(request.headers['X-RokoRAG-Chat-Provider'], provider)
                self.assertEqual(json.loads(request.content)['name_contains'], 'report')
                return httpx.Response(200, json={'request_id': str(uuid4()), 'results': [],
                                                'next_cursor': 'x' * 43, 'subject_verified': True})
            settings = Settings('http://rokorag', issuer='https://auth.example.test', provider=provider)
            backend = SearchClient(settings, httpx.MockTransport(handler))
            server = create_server(settings, backend)
            tools = {tool.name: tool for tool in await server.list_tools()}
            self.assertTrue(tools['list_documents'].annotations.readOnlyHint)
            self.assertEqual(set(tools['list_documents'].inputSchema['properties']),
                             {'name_contains', 'path_prefix', 'limit', 'cursor', 'extensions', 'collection_ids'})
            with patch('mcp.server.auth.middleware.auth_context.get_access_token',
                       return_value=SimpleNamespace(token='token')):
                result = await server.call_tool('list_documents', {'name_contains': 'Report'})
                self.assertIsNotNone(result)
            with self.assertRaises(SearchBackendError):
                await backend.list_documents()

    async def test_listing_response_limits_and_errors(self):
        """
        GIVEN the document listing fixtures used by this case.
        WHEN httpx.Response() runs.
        THEN listing response limits and errors.
        """
        for outcome in [httpx.Response(503, text='private'), httpx.Response(200, content=b'x' * 512001),
                        httpx.Response(200, text='private'), httpx.ReadTimeout('private')]:
            def handler(request):
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            backend = SearchClient(Settings('http://rokorag', issuer='https://auth.example.test'), httpx.MockTransport(handler))
            with self.assertRaises(SearchBackendError) as caught:
                await backend.list_documents(token='token')
            self.assertNotIn('private', str(caught.exception))
