import asyncio
import json
import unittest
from unittest.mock import patch

import httpx
from mcp.server.auth.provider import AccessToken
from starlette.requests import Request
from starlette.testclient import TestClient

from mcp_service.client import SearchClient
from mcp_service.config import Settings
from mcp_service.errors import MESSAGES, retry_after
from mcp_service.server import create_server
from mcp_service.oauth import forward


class WireErrors(unittest.TestCase):
    def test_backend_failures_preserve_status_and_safe_structured_guidance(self):
        """
        GIVEN the MCP errors fixtures used by this case.
        WHEN the client sends POST /mcp.
        THEN response.status_code equals status and result['isError'] is true.
        """
        settings = Settings('http://backend', issuer='https://example.test', provider='claude')
        for status in MESSAGES:
            with self.subTest(status=status):
                backend = SearchClient(settings, httpx.MockTransport(lambda request: httpx.Response(
                    status, text='private backend detail', headers={'Retry-After': '12'})))
                server = create_server(settings, backend)
                with patch('mcp_service.auth.NativeTokenVerifier.verify_token', return_value=AccessToken(
                        token='test-token', client_id='test', scopes=['rokorag.search'], resource=settings.resource)), \
                        TestClient(server.streamable_http_app(), base_url='https://example.test') as client:
                    response = client.post('/mcp', headers={'Authorization': 'Bearer test-token',
                        'Accept': 'application/json, text/event-stream'}, json={
                            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                            'params': {'name': 'list_documents', 'arguments': {}}})
                self.assertEqual(response.status_code, status, response.text)
                result = response.json()['result']
                self.assertTrue(result['isError'])
                error = result['structuredContent']['error']
                self.assertEqual(error['status'], status)
                self.assertEqual(error['code'], MESSAGES[status][0])
                self.assertTrue(error['guidance'])
                self.assertEqual(error['request_id'], response.headers['x-request-id'])
                self.assertEqual(response.headers['retry-after'], '12')
                self.assertNotIn('private backend detail', response.text)
                self.assertEqual('www-authenticate' in response.headers, status == 401)
                metadata = result.get('_meta') or {}
                self.assertEqual('mcp/www_authenticate' in metadata, status == 401)
                if status == 401:
                    self.assertEqual(metadata['mcp/www_authenticate'], [response.headers['www-authenticate']])
                    self.assertIn('error_description=', response.headers['www-authenticate'])

    def test_wire_discovery_advertises_oauth_on_every_tool(self):
        """
        GIVEN the MCP errors fixtures used by this case.
        WHEN the client sends POST /mcp.
        THEN {tool['name'] for tool in tools} equals the expected value and
          tool['securitySchemes'] equals [{'type': 'oauth2', 'scopes':
          ['rokorag.search']}].
        """
        settings = Settings('http://backend', issuer='https://example.test', provider='claude')
        with patch('mcp_service.auth.NativeTokenVerifier.verify_token', return_value=AccessToken(
                token='test', client_id='test', scopes=['rokorag.search'], resource=settings.resource)), \
                TestClient(create_server(settings).streamable_http_app(), base_url=settings.issuer) as client:
            response = client.post('/mcp', headers={'Authorization': 'Bearer test',
                'Accept': 'application/json, text/event-stream'},
                json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        tools = response.json()['result']['tools']
        self.assertEqual({tool['name'] for tool in tools},
                         {'search', 'list_documents', 'get_document', 'list_collections', 'get_source_document'})
        for tool in tools:
            self.assertEqual(tool['securitySchemes'], [{'type': 'oauth2', 'scopes': ['rokorag.search']}])
            self.assertEqual(tool['_meta']['securitySchemes'], tool['securitySchemes'])

    def test_authentication_dependency_status_reaches_client(self):
        """
        GIVEN the MCP errors fixtures used by this case.
        WHEN the client sends POST /mcp.
        THEN response.status_code equals status and response.headers['retry-after']
          equals '10'.
        """
        from mcp_service.errors import BackendFailure
        for status in (403, 429, 500, 503, 504):
            with self.subTest(status=status):
                server = create_server(Settings('http://backend', issuer='https://example.test', provider='claude'))
                with patch('mcp_service.auth.NativeTokenVerifier.verify_token', side_effect=BackendFailure(
                        'Authentication dependency failure', status, '10')), \
                        TestClient(server.streamable_http_app(), base_url='https://example.test') as client:
                    response = client.post('/mcp', headers={'Authorization': 'Bearer test-token'})
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.headers['retry-after'], '10')
                self.assertNotIn('www-authenticate', response.headers)

    def test_retry_after_rejects_unsafe_values(self):
        """
        GIVEN the MCP errors fixtures used by this case.
        WHEN retry_after() runs.
        THEN retry after rejects unsafe values.
        """
        for value in ('12\r\nX-Secret: value', 'private detail', '', None):
            self.assertIsNone(retry_after(value))
        self.assertEqual(retry_after('Wed, 21 Oct 2015 07:28:00 GMT'), 'Wed, 21 Oct 2015 07:28:00 GMT')


class OAuthErrors(unittest.IsolatedAsyncioTestCase):
    async def test_oauth_diagnostics_correlate_without_logging_secrets(self):
        """
        GIVEN the MCP errors case configured with real client and seen.
        WHEN real_client() runs.
        THEN seen equals [response.headers['x-request-id']] and the expected text
          appears in logs.output[0].
        """
        real_client = httpx.AsyncClient
        seen = []
        async def receive():
            return {'type': 'http.request', 'body': b'grant_type=refresh_token&refresh_token=secret-refresh', 'more_body': False}
        def respond(request):
            seen.append(request.headers['x-request-id'])
            return httpx.Response(400, json={'error': 'invalid_grant', 'error_description': 'Expired refresh token: secret-refresh'})
        request = Request({'type': 'http', 'method': 'POST', 'path': '/oauth/token',
                           'headers': [(b'content-type', b'application/x-www-form-urlencoded')]}, receive)
        with patch('mcp_service.oauth.httpx.AsyncClient', side_effect=lambda **kw: real_client(
                transport=httpx.MockTransport(respond), **kw)), self.assertLogs('mcp_service.oauth', level='WARNING') as logs:
            response = await forward(Settings('http://backend', issuer='https://example.test'), request, 'token')
        self.assertEqual(seen, [response.headers['x-request-id']])
        self.assertIn('grant_type=refresh_token status=400 error=invalid_grant', logs.output[0])
        self.assertIn(seen[0], logs.output[0])
        self.assertNotIn('secret-', str(logs.output))
        self.assertIn('Expired refresh token: [redacted]', logs.output[0])

    async def test_incomplete_body_is_bounded_and_reports_408(self):
        """
        GIVEN the MCP errors case configured with request.
        WHEN forward() runs.
        THEN incomplete body is bounded and reports 408.
        """
        async def receive():
            await asyncio.sleep(60)
        request = Request({'type': 'http', 'method': 'POST', 'path': '/oauth/token',
                           'headers': [(b'expect', b'100-continue'), (b'content-length', b'100')]}, receive)
        with patch('mcp_service.oauth.BODY_TIMEOUT_SECONDS', 0.01):
            response = await forward(Settings('http://backend', issuer='https://example.test'), request, 'token')
        self.assertEqual(response.status_code, 408)
        self.assertIn('request_id', json.loads(response.body))

    async def test_oauth_errors_and_retry_after_survive_forwarding(self):
        """
        GIVEN the MCP errors case configured with real client.
        WHEN forward() runs.
        THEN response.status_code equals status and json.loads() equals body.
        """
        real_client = httpx.AsyncClient
        for status, body in ((400, {'error': 'invalid_grant'}), (401, {'error': 'invalid_client'}),
                             (429, {'error': 'temporarily_unavailable'}), (500, {'error': 'server_error'}),
                             (503, {'error': 'temporarily_unavailable'})):
            with self.subTest(status=status):
                async def receive():
                    return {'type': 'http.request', 'body': b'grant_type=refresh_token', 'more_body': False}
                request = Request({'type': 'http', 'method': 'POST', 'path': '/oauth/token',
                                   'headers': [(b'content-type', b'application/x-www-form-urlencoded')]}, receive)
                with patch('mcp_service.oauth.httpx.AsyncClient', side_effect=lambda **kw: real_client(
                        transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body,
                                                                               headers={'Retry-After': '9'})), **kw)):
                    response = await forward(Settings('http://backend', issuer='https://example.test'), request, 'token')
                self.assertEqual(response.status_code, status)
                self.assertEqual(json.loads(response.body), body)
                self.assertEqual(response.headers['retry-after'], '9')

    async def test_disconnect_is_not_an_internal_server_error(self):
        """
        GIVEN the MCP errors case configured with request.
        WHEN forward() runs.
        THEN disconnect is not an internal server error.
        """
        async def receive():
            return {'type': 'http.disconnect'}
        request = Request({'type': 'http', 'method': 'POST', 'path': '/oauth/token', 'headers': []}, receive)
        response = await forward(Settings('http://backend', issuer='https://example.test'), request, 'token')
        self.assertEqual(response.status_code, 408)


class NativeForwardingErrors(unittest.TestCase):
    def test_native_error_logs_share_request_id_and_redact_credentials(self):
        """
        GIVEN the MCP errors case configured with app and identifier.
        WHEN the client sends POST /api/v1/chat/oauth/token.
        THEN response.headers['x-request-id'] equals identifier and identifier appears
          in logs.output[0].
        """
        from fastapi import FastAPI
        from app.api.routes.chat_oauth import router
        app = FastAPI()
        app.include_router(router)
        identifier = 'b27556ed-6059-4ba7-8a26-117ba13caafc'
        with TestClient(app) as client, patch('app.services.native_storage_service.NativeStorageService._exchange',
                return_value={'status': 400, 'body': {'error': 'invalid_client', 'error_description': 'Client registration missing; refresh_token=secret-refresh'}}), \
                self.assertLogs('app.api.routes.chat_oauth', level='WARNING') as logs:
            response = client.post('/api/v1/chat/oauth/token', headers={'X-Request-ID': identifier},
                                   content='grant_type=refresh_token&refresh_token=secret-refresh')
        self.assertEqual(response.headers['x-request-id'], identifier)
        self.assertIn(identifier, logs.output[0])
        self.assertIn('error=invalid_client', logs.output[0])
        self.assertNotIn('secret-', str(logs.output))
        self.assertIn('Client registration missing', logs.output[0])

    def test_diagnostics_keep_custom_errors_and_report_unexpected_structure(self):
        """
        GIVEN the MCP errors fixtures used by this case.
        WHEN error_code() runs.
        THEN error_code() equals 'registration_missing' and error_code() equals
          'non_string_error'.
        """
        from shared.oauth_diagnostics import error_code, error_details, grant_type
        self.assertEqual(error_code({'error': 'registration_missing'}), 'registration_missing')
        self.assertEqual(error_code({'error': ['invalid_grant']}), 'non_string_error')
        self.assertEqual(error_code({'Error': 'invalid_grant'}), 'missing_error')
        details = json.loads(error_details({'error': {'code': 'invalid_grant'}, 'access_token': 'secret-token'}))
        self.assertEqual(details['shape']['error'], {'code': 'str'})
        self.assertEqual(details['shape']['access_token'], 'str')
        self.assertNotIn('secret-token', str(details))
        details = error_details({'error_description': 'Failure\nrefresh_token=secret-value client_secret=another-secret'})
        self.assertNotIn('secret-value', details)
        self.assertNotIn('another-secret', details)
        self.assertEqual(grant_type('grant_type=secret-value'), 'unknown')
        self.assertEqual(grant_type('grant_type=refresh_token&grant_type=authorization_code'), 'unknown')

    def test_native_oauth_status_and_retry_after_reach_api(self):
        """
        GIVEN the MCP errors case configured with app.
        WHEN the client sends POST /api/v1/chat/claude/oauth/token.
        THEN response.status_code equals status and response.json()['error'] equals
          'invalid_grant'.
        """
        from fastapi import FastAPI
        from app.api.routes.chat_oauth import router
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client, patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            for status in (400, 401, 403, 429, 500, 502, 503, 504):
                with self.subTest(status=status):
                    exchange.return_value = {'status': status, 'body': {'error': 'invalid_grant'}, 'retryAfter': '17'}
                    response = client.post('/api/v1/chat/claude/oauth/token', content='grant_type=refresh_token')
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.json()['error'], 'invalid_grant')
                    self.assertEqual(response.headers['retry-after'], '17')
