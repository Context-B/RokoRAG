# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
import hashlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.console_auth_fixtures import add_audit_context
from mcp.server.auth.provider import AccessToken
from mcp_service.config import Settings
from mcp_service.client import SearchClient
from mcp_service.server import create_server
from app.api.routes import source_browser as web
from app.services.source_document_service import SourceDocuments, add_citations
from app.services.document_retrieval_service import DocumentUnavailable
from shared.source_documents import SourceDocumentSettings, https_origin


class SourceTests(unittest.TestCase):
    def test_approval_page_stays_still_and_continue_finishes_authorization(self):
        """
        GIVEN the source documents fixtures used by this case.
        WHEN web.dispatch() runs.
        THEN approval page stays still and continue finishes authorization.
        """
        import re
        with patch.object(web, 'configuration'), patch.object(web, 'browser') as native:
            native.return_value = {'approved': False, 'approval': 'A'*32, 'document': str(uuid4())}
            data = web.BrowserDispatch(action='approval', session='B'*64)
            response = web.dispatch(data)
            body = response.body.decode()
            self.assertNotIn('http-equiv="refresh"', body)
            self.assertIn('step 4 of the RokoRAG setup wizard', body)
            self.assertNotIn('Citation URLs', body)
            self.assertIn('Copy code', body)
            self.assertIn('Check approval', body)
            self.assertIn('format=json', body)
            self.assertIn('code.focus(); code.select();', body)
            nonce = re.search(r'<script nonce="([0-9a-f]{32})">', body).group(1)
            self.assertIn("script-src 'nonce-" + nonce + "'", response.headers['content-security-policy'])
            self.assertNotIn('unsafe-inline', response.headers['content-security-policy'])
            document = str(uuid4())
            native.return_value = {'approved': True, 'document': document}
            response = web.dispatch(data)
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers['location'], '/d/' + document)

    def test_disabled_and_older_native_do_not_advertise_links(self):
        """
        GIVEN the source documents fixtures used by this case.
        WHEN citation_origin() runs.
        THEN citation_origin() is absent and native receives no calls.
        """
        from app.services.source_document_service import citation_origin
        from app.services.native_storage_service import NativeStorageError
        with patch('app.services.source_document_service.SourceDocumentSettings') as settings, \
                patch('app.services.source_document_service.browser') as native:
            settings.return_value.get.return_value = {'enabled': False, 'effective_origin': 'https://rag.example.com'}
            self.assertIsNone(citation_origin())
            native.assert_not_called()
            settings.return_value.get.return_value['enabled'] = True
            native.side_effect = NativeStorageError('old Native', 404)
            self.assertIsNone(citation_origin())

    def test_all_public_document_models_drop_internal_fields(self):
        """
        GIVEN the source documents case configured with row and listing.
        WHEN model_dump() runs.
        THEN field is absent from json.dumps().
        """
        from shared.source_documents import PublicDocumentList, PublicDocumentText
        row = {'document_id': str(uuid4()), 'name': 'doc', 'source_url': 'https://rag.example.com/d/id',
               'path': '/private/storage', 'ocr_requested': True, 'source_id': 'internal', 'secret': 'token'}
        listing = PublicDocumentList.model_validate({'results': [row], 'subject_verified': True}).model_dump()
        document = PublicDocumentText.model_validate({**row, 'segments': [], 'subject_verified': True}).model_dump()
        for value in (listing, document):
            for field in ('path', 'ocr_requested', 'source_id', 'secret', 'subject_verified'):
                self.assertNotIn(field, json.dumps(value, default=str))

    def test_settings_default_to_claude_and_validate_explicit_origin(self):
        """
        GIVEN the source documents case configured with store.
        WHEN store.get() runs.
        THEN store.get()['effective_origin'] equals 'https://rag.example.com' and
          https_origin() equals 'https://internal:8443'.
        """
        store = SourceDocumentSettings('unused')
        store.query = MagicMock(side_effect=[[{'enabled': True, 'origin': ''}], [{'public_origin': 'https://rag.example.com'}]])
        self.assertEqual(store.get()['effective_origin'], 'https://rag.example.com')
        self.assertEqual(https_origin('https://internal:8443/'), 'https://internal:8443')
        self.assertEqual(https_origin('https://EXAMPLE.com:443/'), 'https://example.com')
        for value in ['http://example.com', 'https://user:pass@example.com', 'https://example.com/d', 'https://example.com/?token=x', 'https://bad"host', 'https://example.com:0']:
            with self.assertRaises(ValueError):
                https_origin(value)

    def test_source_lookup_needs_native_authorization_and_rejects_stub(self):
        """
        GIVEN the source documents case configured with document.
        WHEN SourceDocuments(repo).lookup() runs.
        THEN source lookup needs native authorization and rejects stub.
        """
        document = (uuid4(), 'file.pdf', f'/data/rokorag/sources/native/{uuid4()}/file.pdf')
        repo, auth = MagicMock(), MagicMock(allow_all_documents=False)
        repo.document.return_value = document
        auth.authorize.return_value = [True]
        with patch('app.services.source_document_service.citation_origin', return_value='https://rag.example.com'):
            value = SourceDocuments(repo).lookup(document[0], 'token', auth)
        self.assertEqual(value.source_url, f'https://rag.example.com/d/{document[0]}')
        self.assertEqual(set(value.model_dump()), {'document_id', 'name', 'source_url'})
        auth.validate.assert_called_once_with('token')
        for stub, allowed in [(False, [False]), (True, [True])]:
            auth.allow_all_documents, auth.authorize.return_value = stub, allowed
            with self.assertRaises(DocumentUnavailable):
                SourceDocuments(repo).lookup(document[0], 'token', auth)

    def test_search_citations_are_configured_not_derived_from_path(self):
        """
        GIVEN the source documents case configured with identifier.
        WHEN add_citations() runs.
        THEN search citations are configured not derived from path.
        """
        identifier = str(uuid4())
        value = {'results': [{'document_id': identifier, 'source': {'name': 'file', 'path': '/private/secret'}}]}
        with patch('app.services.source_document_service.citation_origin', return_value='https://rag.example.com'):
            add_citations(value)
        self.assertEqual(value['results'][0]['source']['source_url'], 'https://rag.example.com/d/' + identifier)

    def test_mcp_wire_filters_internal_metadata_and_exposes_citations(self):
        """
        GIVEN the source documents case configured with URL and backend.
        WHEN the client sends POST /mcp.
        THEN response.status_code equals 200 and data['results'][0]['source'] equals
          {'name': 'Document', 'source_url': url}.
        """
        identifier, chunk = str(uuid4()), str(uuid4())
        url = 'https://rag.example.com/d/' + identifier
        result = dict(request_id=str(uuid4()), subject_verified=True, truncated=False, results=[dict(
            document_id=identifier, chunk_id=chunk, chunk_index=0, score=0.9, text='Excerpt',
            source={'name': 'Document', 'path': '/private/internal', 'source_url': url, 'secret': 'private'})])
        settings = Settings('http://backend', issuer='https://rag.example.com', provider='claude')
        backend = SearchClient(settings, httpx.MockTransport(lambda _: httpx.Response(200, json=result)))
        server = create_server(settings, backend)
        token = AccessToken(token='test', client_id='client', scopes=['rokorag.search'], resource=settings.resource)
        with patch('mcp_service.auth.NativeTokenVerifier.verify_token', return_value=token), TestClient(server.streamable_http_app(), base_url=settings.issuer) as client:
            response = client.post('/mcp', headers={'Authorization': 'Bearer test', 'Accept': 'application/json, text/event-stream'},
                json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'search', 'arguments': {'query': 'test'}}})
            self.assertEqual(response.status_code, 200)
            data = response.json()['result']['structuredContent']
            self.assertEqual(data['results'][0]['source'], {'name': 'Document', 'source_url': url})
            self.assertNotIn('subject_verified', data)
            self.assertNotIn('/private', response.text)
            self.assertNotIn('secret', response.text)


class BrowserTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(web.router)
        self.client = TestClient(app, base_url='https://rag.example.com')
        self.config = patch.object(web, 'configuration', return_value={'enabled': True, 'effective_origin': 'https://rag.example.com'})
        self.config.start()
        self.addCleanup(self.config.stop)
        self.identifier = str(uuid4())

    def test_first_click_starts_independent_browser_approval(self):
        """
        GIVEN the source documents fixtures used by this case.
        WHEN self.client.get() runs.
        THEN first click starts independent browser approval.
        """
        with patch.object(web, 'browser', return_value={'session': 'A' * 64, 'approval': 'B' * 32, 'redirect': None}) as native:
            response = self.client.get('/d/' + self.identifier, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['location'], '/documents/approval?document=' + self.identifier)
        cookie = response.headers['set-cookie']
        for value in ('Secure', 'HttpOnly', 'SameSite=lax'):
            self.assertIn(value, cookie)
        native.assert_called_once_with('begin', origin='https://rag.example.com', document=self.identifier)

    def test_disabled_links_cannot_serve_previously_shared_document(self):
        """
        GIVEN the source documents fixtures used by this case.
        WHEN self.client.get() runs.
        THEN disabled links cannot serve previously shared document.
        """
        from fastapi import HTTPException
        with patch.object(web, 'configuration', side_effect=HTTPException(404)), patch.object(web, 'SourceDocuments') as source:
            self.assertEqual(self.client.get('/d/' + self.identifier).status_code, 404)
            source.assert_not_called()

    def test_status_polling_does_not_expose_code_or_session_and_never_restarts(self):
        """
        GIVEN the source documents fixtures used by this case.
        WHEN response.json() runs.
        THEN status polling does not expose code or session and never restarts.
        """
        from app.services.native_storage_service import NativeStorageError
        self.client.cookies.set(web.COOKIE, 'A' * 64)
        with patch.object(web, 'browser') as native:
            native.return_value = {'approved': False, 'approval': 'PRIVATE', 'document': self.identifier}
            response = self.client.get('/documents/session?format=json')
            self.assertEqual(response.json(), {'state': 'waiting'})
            self.assertIn('no-store', response.headers['cache-control'])
            native.return_value['approved'] = True
            response = self.client.get('/documents/session?format=json')
            self.assertEqual(response.json(), {'state': 'approved', 'redirect': '/d/' + self.identifier})
            native.side_effect = NativeStorageError('expired', 401)
            self.assertEqual(self.client.get('/documents/session?format=json').json(), {'state': 'expired'})
            response = self.client.get('/documents/approval?document=' + self.identifier)
            self.assertIn('Get a new code', response.text)
            self.assertIn('/documents/login?document=' + self.identifier, response.text)
            native.side_effect = NativeStorageError('offline', 503)
            self.assertEqual(self.client.get('/documents/session?format=json').status_code, 503)
            self.assertTrue(all(call.args[0] == 'poll' for call in native.call_args_list))
        self.client.cookies.clear()
        self.assertEqual(self.client.get('/documents/session?format=json').json(), {'state': 'expired'})

    def test_browser_administration_requires_administrator_and_csrf_dependency(self):
        """
        GIVEN the source documents fixtures used by this case.
        WHEN the client sends POST /api/v1/documents/browser/admin.
        THEN browser administration requires administrator and CSRF dependency.
        """
        from fastapi import HTTPException
        from app.services.console_storage_authorization import require_chat_administrator
        def denied():
            raise HTTPException(403, 'Administrator or CSRF check failed')
        self.client.app.dependency_overrides[require_chat_administrator] = denied
        with patch.object(web, 'browser') as native:
            self.assertEqual(self.client.post('/api/v1/documents/browser/admin', json={'operation': 'approve', 'code': 'A'*32}).status_code, 403)
            native.assert_not_called()

    def test_streams_file_with_safe_headers_and_closes_on_head(self):
        """
        GIVEN source documents with safe headers and closes on head.
        WHEN self.client.get() runs.
        THEN response.status_code equals 206 and response.content equals b'abcd'.
        """
        self.client.cookies.set(web.COOKIE, 'A' * 64)
        metadata = SimpleNamespace(size=10, offset=2, length=4, partial=True, etag='"version"')
        close = MagicMock()
        with patch.object(web, 'SourceDocuments') as source:
            source.return_value.open.return_value = ('private.html', metadata, iter([b'abcd']), close)
            response = self.client.get('/d/' + self.identifier, headers={'Range': 'bytes=2-5'})
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.content, b'abcd')
            self.assertEqual(response.headers['content-range'], 'bytes 2-5/10')
            self.assertTrue(response.headers['content-disposition'].startswith('attachment'))
            self.assertEqual(response.headers['x-content-type-options'], 'nosniff')
            close.assert_called()
            source.return_value.open.return_value = ('file.pdf', metadata, iter([]), close)
            response = self.client.head('/d/' + self.identifier)
            self.assertEqual(response.content, b'')
            source.return_value.open.assert_called_with(UUID(self.identifier), 'A' * 64, '', True, '')
            for method in ('get', 'head'):
                with self.subTest(method=method, filename='picture.PNG'):
                    source.return_value.open.return_value = ('picture.PNG', metadata, iter([b'abcd']), close)
                    response = getattr(self.client, method)('/d/' + self.identifier)
                    self.assertEqual(response.headers['content-type'], 'image/png')
                    self.assertTrue(response.headers['content-disposition'].startswith('inline;'))
                    self.assertIn("img-src 'self'", response.headers['content-security-policy'])
                    self.assertEqual(response.content, b'abcd' if method == 'get' else b'')

    def test_callback_binds_state_to_cookie_and_returns_to_native_document(self):
        """
        GIVEN the source documents fixtures used by this case.
        WHEN the client sends GET /documents/callback?code=synthetic&state=state.
        THEN callback binds state to cookie and returns to native document.
        """
        self.client.cookies.set(web.COOKIE, 'A' * 64)
        with patch.object(web, 'browser', return_value={'approved': True, 'document': self.identifier}) as native:
            response = self.client.get('/documents/callback?code=synthetic&state=state', follow_redirects=False)
        native.assert_called_once_with('callback', session='A' * 64, state='state', code='synthetic')
        self.assertEqual(response.headers['location'], '/d/' + self.identifier)

    def test_logout_requires_csrf_and_calls_native(self):
        """
        GIVEN the source documents fixtures used by this case.
        WHEN the client sends POST /documents/logout.
        THEN logout requires CSRF and calls native.
        """
        self.client.cookies.set(web.COOKIE, 'A' * 64)
        with patch.object(web, 'browser', return_value={'loggedOut': True}) as native:
            self.assertEqual(self.client.post('/documents/logout', data={'csrf': 'wrong'}).status_code, 403)
            native.assert_not_called()
            self.assertEqual(self.client.post('/documents/logout', data={'csrf': hashlib.sha256(('A' * 64).encode()).hexdigest()}).status_code, 200)
            native.assert_called_once_with('logout', session='A' * 64)


class RelayTests(unittest.TestCase):
    def test_public_relay_excludes_admin_and_moves_oauth_codes_out_of_urls(self):
        """
        GIVEN the source documents case configured with server and seen.
        WHEN the client sends POST /api/v1/documents/browser/admin.
        THEN response.status_code equals 303 and 'HttpOnly' appears in
          response.headers['set-cookie'].
        """
        settings = Settings('http://backend', issuer='https://rag.example.com', provider='claude')
        server = create_server(settings)
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(303, headers={'Location': '/d/' + str(uuid4()), 'Cache-Control': 'no-store',
                                              'Set-Cookie': '__Host-rokorag_documents=' + 'A' * 64 + '; Secure; HttpOnly; Path=/'},
                                  stream=httpx.ByteStream(b''))
        original = httpx.AsyncClient
        with patch('mcp_service.source_browser.httpx.AsyncClient', side_effect=lambda **kwargs: original(
                **kwargs, transport=httpx.MockTransport(handler))), TestClient(server.streamable_http_app(), base_url=settings.issuer) as client:
            response = client.get('/documents/callback?code=synthetic-secret&state=state', follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            self.assertIn('HttpOnly', response.headers['set-cookie'])
            self.assertEqual(seen[0].url.path, '/api/v1/documents/browser/dispatch')
            self.assertEqual(seen[0].url.query, b'')
            self.assertEqual(json.loads(seen[0].content)['code'], 'synthetic-secret')
            client.get('/documents/session?format=json&extra=discard', follow_redirects=False)
            payload = json.loads(seen[-1].content)
            self.assertEqual(payload['format'], 'json')
            self.assertNotIn('extra', payload)
            before = len(seen)
            self.assertEqual(client.post('/documents/admin').status_code, 404)
            self.assertEqual(client.post('/api/v1/documents/browser/admin').status_code, 404)
            self.assertEqual(len(seen), before)


class ConsoleTests(unittest.TestCase):
    def test_inline_and_standalone_approval_share_validation_and_forward_admin_context(self):
        """
        GIVEN the source documents case configured with app.
        WHEN the client sends POST /admin/chat-clients/browser-access.
        THEN 'browser-approval-form' is absent from page and 'No approval code is
          needed' appears in page.
        """
        from console import chat_clients
        app = FastAPI(); app.include_router(chat_clients.router)
        with patch('console.chat_clients._post_chat', return_value=(200, {'approved': True})) as native, TestClient(app) as client:
            page = client.get('/admin/chat-clients/browser-access').text
            self.assertNotIn('browser-approval-form', page)
            self.assertIn('No approval code is needed', page)
            self.assertNotIn('name="origin"', page)
            response = client.post('/admin/chat-clients/browser-access', data={'code': ' \n' + 'ab'*16 + '\t ', 'confirm': 'on'},
                                   headers={'X-CSRF-Token': 'csrf-test'}, cookies={'rokorag_console_session': 'admin-session'})
            self.assertTrue(response.json()['approved'])
            self.assertEqual(native.call_args.args[1], {'operation': 'approve', 'code': 'AB'*16})
            self.assertEqual(native.call_args.args[2], {'X-RokoRAG-Console-CSRF': 'csrf-test', 'X-RokoRAG-Console-Session': 'admin-session'})
            native.reset_mock()
            for payload in ({'code': 'A'*32}, {'code': 'A'*15+' '+'A'*16, 'confirm': 'on'}, {'code': 'invalid', 'confirm': 'on'}):
                self.assertEqual(client.post('/admin/chat-clients/browser-access', data=payload).status_code, 400)
            native.assert_not_called()
            for status, word in ((401, 'expired'), (403, 'Administrator'), (503, 'Native')):
                native.return_value = status, {}
                response = client.post('/admin/chat-clients/browser-access', data={'code': 'A'*32, 'confirm': 'on'})
                self.assertIn(word, response.json()['error'])

    def test_console_default_toggle_and_separate_browser_approval(self):
        """
        GIVEN source citation links are enabled and a separate browser approval is
          available.
        WHEN the administrator clears the settings checkbox and later approves a browser
          code.
        THEN the unchecked toggle saves as disabled and only approval submits the code
          to the native service.
        """
        from console import chat_clients
        app = FastAPI()
        add_audit_context(app)
        app.include_router(chat_clients.router)
        with patch('shared.source_documents.SourceDocumentSettings') as store, \
                patch('console.chat_clients._post_chat', return_value=(200, {'supported': True, 'approved': True})) as native, TestClient(app) as client:
            store.return_value.get.return_value = {'enabled': True, 'origin': '', 'effective_origin': 'https://rag.example.com'}
            response = client.get('/admin/chat-clients/citations')
            self.assertEqual(response.status_code, 200)
            self.assertIn('name="enabled" checked', response.text)
            self.assertIn('Approve browser access', response.text)
            self.assertIn('hx-post="/admin/chat-clients/citations"', response.text)
            client.post('/admin/chat-clients/citations', data={'action': 'save', 'origin': ''})
            store.return_value.save.assert_called_once_with(False, '')
            native.reset_mock()
            client.post('/admin/chat-clients/citations', data={'action': 'approve', 'code': ' A' + 'b' * 31 + ' ', 'confirm': 'on'})
            self.assertEqual(native.call_args_list[0].args[1], {'operation': 'approve', 'code': 'A' + 'B' * 31})


class StreamCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_tool_explains_unavailable_configuration(self):
        """
        GIVEN the source documents case configured with client.
        WHEN client.get_source_document() runs.
        THEN SearchBackendError is raised and 'Citation URLs' appears in str().
        """
        from mcp_service.client import SearchBackendError
        client = SearchClient(Settings('http://backend', issuer='https://rag.example.test'), httpx.MockTransport(lambda _: httpx.Response(503, text='private failure')))
        with self.assertRaises(SearchBackendError) as failure:
            await client.get_source_document(str(uuid4()), token='token')
        self.assertIn('Citation URLs', str(failure.exception))
        self.assertNotIn('private failure', str(failure.exception))

    async def test_disconnect_before_body_still_closes_upstream(self):
        """
        GIVEN the source documents case configured with close.
        WHEN iter() runs.
        THEN ClientDisconnect is raised and close receives the expected call.
        """
        from shared.streaming_response import ClosingStreamingResponse
        from starlette.background import BackgroundTask
        from starlette.requests import ClientDisconnect
        close = MagicMock()
        response = ClosingStreamingResponse(iter([b'data']), background=BackgroundTask(close))
        async def send(message):
            raise OSError('client disconnected before response headers')
        async def receive():
            return {'type': 'http.disconnect'}
        with self.assertRaises(ClientDisconnect):
            await response({'type': 'http', 'asgi': {'spec_version': '2.4'}}, receive, send)
        close.assert_called_once()
