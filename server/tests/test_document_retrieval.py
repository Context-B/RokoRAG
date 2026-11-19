# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import os
import unittest
from unittest.mock import MagicMock, patch
from types import SimpleNamespace
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.routes.documents import router
from app.services.chat_authorization import ChatAuthenticationError
from app.services.document_retrieval_service import (
    DocumentRetrievalService, DocumentUnavailable, DocumentChanged, InvalidDocumentCursor,
)
from shared.document_retrieval import DocumentGetInput, DocumentGetResult
from mcp_service.client import SearchClient, SearchBackendError
from mcp_service.config import Settings
from mcp_service.server import create_server


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.document = (uuid4(), 'private.txt', f'/data/rokorag/sources/native/{uuid4()}/private.txt', uuid4(), uuid4(), True)
        self.repo = MagicMock()
        self.repo.document.return_value = self.document
        self.repo.position.return_value = (0, 0)
        self.repo.continuation.return_value = 'x' * 43
        self.auth = MagicMock(allow_all_documents=False)
        self.auth.authorize.return_value = [True]
        self.service = DocumentRetrievalService(self.repo)

    def get(self, **kwargs):
        return self.service.get_authorized(DocumentGetInput(document_id=self.document[0], **kwargs), 'token', self.auth)

    def test_ordered_chunks_preserve_duplicate_text_and_unicode(self):
        """
        GIVEN the document retrieval fixtures used by this case.
        WHEN self.get() runs.
        THEN [s.text for s in result.segments] equals ['A😀é', 'A😀é'] and
          result.next_cursor is absent.
        """
        self.repo.chunks.return_value = [(uuid4(), 0, 3, 'A😀é'), (uuid4(), 1, 3, 'A😀é')]
        result = self.get()
        self.assertEqual([s.text for s in result.segments], ['A😀é', 'A😀é'])
        self.assertIsNone(result.next_cursor)
        self.auth.validate.assert_called_once_with('token')
        self.assertFalse(self.auth.trace_files)
        self.assertTrue(result.ocr_requested)

    def test_partial_chunk_and_exact_boundary(self):
        """
        GIVEN the document retrieval fixtures used by this case.
        WHEN self.get() runs.
        THEN self.get(max_chars=3).segments[0].text equals 'abc' and
          self.repo.continuation.call_args.args[1] equals (0, 3).
        """
        self.repo.chunks.return_value = [(uuid4(), 0, 6, 'abcdef'), (uuid4(), 1, 3, 'xyz')]
        self.assertEqual(self.get(max_chars=3).segments[0].text, 'abc')
        self.assertEqual(self.repo.continuation.call_args.args[1], (0, 3))
        self.get(max_chars=6)
        self.assertEqual(self.repo.continuation.call_args.args[1], (1, 0))
        self.repo.position.return_value = (0, 3)
        self.repo.chunks.return_value = [(uuid4(), 0, 6, 'def')]
        result = self.get(cursor='x' * 43, max_chars=3)
        self.assertEqual(result.segments[0].offset, 3)
        self.assertIsNone(result.next_cursor)

    def test_empty_document_and_segment_count_bound(self):
        """
        GIVEN the document retrieval fixtures used by this case.
        WHEN self.get() runs.
        THEN self.get().segments equals [] and self.get().ocr_requested is absent.
        """
        self.repo.chunks.return_value = []
        self.assertEqual(self.get().segments, [])
        self.repo.document.return_value = (*self.document[:5], None)
        self.assertIsNone(self.get().ocr_requested)
        self.repo.document.return_value = self.document
        self.repo.chunks.return_value = [(uuid4(), i, 1, 'x') for i in range(101)]
        result = self.get()
        self.assertEqual(len(result.segments), 100)
        self.assertEqual(self.repo.continuation.call_args.args[1], (100, 0))

    def test_denied_missing_and_unsupported_do_not_read_content(self):
        """
        GIVEN the document retrieval fixtures used by this case.
        WHEN self.get() runs.
        THEN DocumentUnavailable is raised and self.repo.chunks receives no calls.
        """
        self.auth.authorize.return_value = [False]
        with self.assertRaises(DocumentUnavailable): self.get()
        self.repo.document.return_value = None
        with self.assertRaises(DocumentUnavailable): self.get()
        self.repo.document.return_value = (*self.document[:2], '/unsupported', *self.document[3:])
        with self.assertRaises(DocumentUnavailable): self.get()
        self.repo.chunks.assert_not_called()
        self.repo.position.assert_not_called()

    def test_generation_path_and_active_state_change_fail_closed(self):
        """
        GIVEN the document retrieval fixtures used by this case.
        WHEN self.get() runs.
        THEN DocumentChanged is raised and self.repo.continuation receives no calls.
        """
        self.repo.chunks.return_value = [(uuid4(), 0, 3, 'abc')]
        for changed in [None, (*self.document[:3], uuid4(), *self.document[4:]),
                        (*self.document[:2], '/changed', *self.document[3:])]:
            self.repo.document.side_effect = [self.document, changed]
            with self.assertRaises(DocumentChanged): self.get(max_chars=1)
        self.repo.continuation.assert_not_called()

    def test_revocation_and_invalid_decisions(self):
        """
        GIVEN the document retrieval fixtures used by this case.
        WHEN self.get() runs.
        THEN RuntimeError is raised and ChatAuthenticationError is raised.
        """
        for decisions in [[], [1], [True, True]]:
            self.auth.authorize.return_value = decisions
            with self.assertRaises(RuntimeError): self.get()
        self.auth.authorize.return_value = [True]
        self.repo.chunks.return_value = []
        self.auth.validate.side_effect = ChatAuthenticationError()
        with self.assertRaises(ChatAuthenticationError): self.get()

    def test_input_limits(self):
        """
        GIVEN the document retrieval fixtures used by this case.
        WHEN the test evaluates the prepared state.
        THEN input limits.
        """
        for values in [{'max_chars': 0}, {'max_chars': 32001}, {'max_chars': True},
                       {'cursor': 'bad'}, {'sid': 'injected'}]:
            with self.assertRaises(ValidationError):
                DocumentGetInput(document_id=uuid4(), **values)


class RetrievalApiTests(unittest.TestCase):
    def test_errors_and_no_sensitive_diagnostics(self):
        """
        GIVEN the document retrieval case configured with app.
        WHEN the client sends POST /api/v1/documents/get.
        THEN status_code equals 401 and status_code equals status.
        """
        app = FastAPI(); app.include_router(router)
        with TestClient(app) as client, patch.dict(os.environ, {'MCP_AUTH_MODE': 'native_single_user'}):
            body = {'document_id': str(uuid4())}
            self.assertEqual(client.post('/api/v1/documents/get', json=body).status_code, 401)
            with patch('app.api.routes.documents.native_identity', return_value=(MagicMock(), 'token')), \
                    patch('app.api.routes.documents.DocumentRetrievalService') as service:
                for error, status in [(DocumentUnavailable(),404), (DocumentChanged(),409),
                                      (InvalidDocumentCursor(),422), (ChatAuthenticationError(),401)]:
                    service.return_value.get_authorized.side_effect = error
                    self.assertEqual(client.post('/api/v1/documents/get', json=body).status_code, status)
                service.return_value.get_authorized.side_effect = RuntimeError('private contents')
                with self.assertLogs('app.api.routes.documents') as logs:
                    response = client.post('/api/v1/documents/get', json=body)
                self.assertEqual(response.status_code,503)
                self.assertNotIn('private contents', response.text + str(logs.output))


class RetrievalMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_providers_forward_credentials_and_hide_response_traces(self):
        """
        GIVEN the document retrieval fixtures used by this case.
        WHEN httpx.Response() runs.
        THEN request.url.path equals '/api/v1/documents/get' and
          request.headers['Authorization'] equals 'Bearer token'.
        """
        for provider in ['claude', 'openai']:
            identifier = str(uuid4())
            def handler(request):
                self.assertEqual(request.url.path, '/api/v1/documents/get')
                self.assertEqual(request.headers['Authorization'], 'Bearer token')
                self.assertEqual(request.headers['X-RokoRAG-Chat-Provider'], provider)
                self.assertEqual(json.loads(request.content)['document_id'], identifier)
                return httpx.Response(200, json={'request_id':str(uuid4()),'document_id':identifier,
                    'name':'private-name','path':'private-path','segments':[], 'subject_verified':True})
            settings = Settings('http://rokorag', issuer='https://rokorag.example.test', provider=provider)
            backend = SearchClient(settings, httpx.MockTransport(handler))
            server = create_server(settings, backend)
            tools = {t.name:t for t in await server.list_tools()}
            self.assertTrue(tools['get_document'].annotations.readOnlyHint)
            with patch('mcp.server.auth.middleware.auth_context.get_access_token', return_value=SimpleNamespace(token='token')), \
                    patch.dict(os.environ, {'ROKORAG_SEARCH_TRACE':'true'}), self.assertLogs('rokorag.search_trace') as logs:
                await server.call_tool('get_document', {'document_id':identifier})
            self.assertNotIn('private-', str(logs.output))
            with self.assertRaises(SearchBackendError): await backend.get_document(identifier)
