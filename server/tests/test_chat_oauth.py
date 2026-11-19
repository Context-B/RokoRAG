# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import os
import unittest
from unittest.mock import patch, Mock, AsyncMock

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient
from app.api.routes.chat_oauth import router
from app.services.native_storage_service import NativeStorageError
from mcp_service.config import Settings
from mcp_service.server import create_server


class OAuthForwardingTests(unittest.TestCase):
    def test_approval_script_nonce_survives_forwarding_without_loosening_csp(self):
        """
        GIVEN the chat OAuth fixtures used by this case.
        WHEN authorization_response() runs.
        THEN "script-src 'nonce-" + 'A' * 32 + "'" appears in
          response.headers['content-security-policy'] and 'unsafe-inline' is absent from
          response.headers['content-security-policy'].
        """
        from shared.chat_providers import authorization_response
        value = {'status': 200, 'text': '<html>approval</html>', 'contentType': 'text/html',
                 'location': None, 'scriptNonce': 'A'*32}
        response = authorization_response(value, 'https://rag.example')
        self.assertIn("script-src 'nonce-" + 'A'*32 + "'", response.headers['content-security-policy'])
        self.assertNotIn('unsafe-inline', response.headers['content-security-policy'])
        for nonce in ("x'; script-src *", '', ['A'*32]):
            with self.assertRaises(ValueError):
                authorization_response(dict(value, scriptNonce=nonce), 'https://rag.example')

    def test_backend_oauth_works_without_mcp_service_package(self):
        """
        GIVEN the chat OAuth case configured with original import and app.
        WHEN client.post() runs.
        THEN backend OAuth works without MCP service package.
        """
        import builtins
        original_import = builtins.__import__
        def backend_import(name, *args, **kwargs):
            if name == 'mcp_service' or name.startswith('mcp_service.'):
                raise ModuleNotFoundError("No module named 'mcp_service'")
            return original_import(name, *args, **kwargs)
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client, patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange, \
                patch.dict(os.environ, {'ROKORAG_CLAUDE_RUNTIME_FILE': '', 'ROKORAG_CLAUDE_ORIGIN': 'https://rag.example.com'}), \
                patch('builtins.__import__', side_effect=backend_import):
            for operation, status in [('resource', 200), ('metadata', 200), ('register', 201), ('token', 400)]:
                exchange.return_value = {'status': status, 'body': {'result': 'synthetic'}, 'retryAfter': '12'}
                response = client.post('/api/v1/chat/claude/oauth/' + operation, content='synthetic')
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.headers['retry-after'], '12')

    def test_console_approval_requires_real_admin_session_and_csrf(self):
        """
        GIVEN the chat OAuth case configured with app and connection.
        WHEN the client sends POST /api/v1/chat/approve.
        THEN console approval requires real admin session and CSRF.
        """
        app = FastAPI()
        app.include_router(router)
        connection = Mock()
        admin_row = None
        def execute(statement, *args):
            result = Mock()
            result.fetchone.return_value = None if 'identity_bootstrap' in statement else admin_row
            return result
        connection.execute.side_effect = execute
        with patch('app.api.audited_admin_route.record', new_callable=AsyncMock), TestClient(app) as client, patch('app.services.console_storage_authorization.psycopg.connect') as connect, \
                patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            connect.return_value.__enter__.return_value = connection
            result = client.post('/api/v1/chat/approve', json={'code': 'A'*32})
            self.assertEqual(result.status_code, 403)
            exchange.assert_not_called()
            import hashlib
            admin_row = (['rokorag-pipeline-admin'], hashlib.sha256(b'csrf').hexdigest(), 'https://identity.test', 'user', 'user', '12345678-1234-1234-1234-123456789abc')
            result = client.post('/api/v1/chat/approve', json={'code': 'A'*32}, headers={'x-rokorag-console-session': 'session'})
            self.assertEqual(result.status_code, 403)
            exchange.assert_not_called()
            exchange.return_value = {'approved': True}
            result = client.post('/api/v1/chat/approve', json={'code': 'A'*32},
                headers={'x-rokorag-console-session': 'session', 'x-rokorag-console-csrf': 'csrf'})
            self.assertEqual(result.status_code, 410)
            exchange.assert_not_called()
            exchange.side_effect = NativeStorageError('private', status=409)
            result = client.post('/api/v1/chat/approve', json={'code': 'A'*32},
                headers={'x-rokorag-console-session': 'session', 'x-rokorag-console-csrf': 'csrf'})
            self.assertEqual(result.status_code, 410)
            self.assertNotIn('private', result.text)

    def test_console_approval_rejects_development_without_session(self):
        """
        GIVEN the chat OAuth case configured with app and connection.
        WHEN the client sends POST /api/v1/chat/approve.
        THEN console approval rejects development without session.
        """
        app = FastAPI()
        app.include_router(router)
        connection = Mock()
        connection.execute.return_value.fetchone.return_value = (True,)
        with patch('app.api.audited_admin_route.record', new_callable=AsyncMock), TestClient(app) as client, patch('app.services.console_storage_authorization.psycopg.connect') as connect, \
                patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            connect.return_value.__enter__.return_value = connection
            exchange.return_value = {'approved': True}
            result = client.post('/api/v1/chat/approve', json={'code': 'A'*32})
            self.assertEqual(result.status_code, 403)
            exchange.assert_not_called()

    def test_backend_uses_fixed_paired_operation_and_preserves_oauth_errors(self):
        """
        GIVEN the chat OAuth case configured with app.
        WHEN the client sends POST /api/v1/chat/oauth/token.
        THEN backend uses fixed paired operation and preserves OAuth errors.
        """
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client, patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            exchange.return_value = {'status': 400, 'body': {'error': 'invalid_grant'}}
            result = client.post('/api/v1/chat/oauth/token', content='grant_type=refresh_token&refresh_token=synthetic')
            self.assertEqual(result.status_code, 400)
            self.assertEqual(result.json(), {'error': 'invalid_grant'})
            exchange.assert_called_once_with('POST', '/chat/oauth',
                {'operation': 'token', 'body': 'grant_type=refresh_token&refresh_token=synthetic'}, limit=65536)
            exchange.reset_mock()
            self.assertEqual(client.post('/api/v1/chat/oauth/arbitrary').status_code, 404)
            self.assertEqual(client.post('/api/v1/chat/oauth/token', content=b'x'*32769).status_code, 413)
            exchange.assert_not_called()
            exchange.side_effect = NativeStorageError('private diagnostics')
            result = client.post('/api/v1/chat/oauth/metadata')
            self.assertEqual(result.status_code, 503)
            self.assertNotIn('private diagnostics', result.text)

    def test_cloudflare_metadata_and_token_forwarding_leave_search_protected(self):
        """
        GIVEN the chat OAuth case configured with real client and requests.
        WHEN the client sends POST /oauth/register.
        THEN challenge.status_code equals 401 and the expected text appears in
          challenge.headers['www-authenticate'].
        """
        from mcp_service import oauth
        real_client = httpx.AsyncClient
        requests = []
        def backend(request):
            requests.append(request)
            if request.url.path.endswith('/resource'):
                return httpx.Response(200, json={
                    'resource': 'https://chatgpt.example.com/mcp',
                    'authorization_servers': ['https://chatgpt.example.com'],
                    'scopes_supported': ['rokorag.search'],
                    'bearer_methods_supported': ['header']})
            if request.url.path.endswith('/metadata'):
                return httpx.Response(200, json={
                    'issuer': 'https://chatgpt.example.com/',
                    'authorization_endpoint': 'https://chatgpt.example.com/oauth/authorize',
                    'token_endpoint': 'https://chatgpt.example.com/oauth/token',
                    'code_challenge_methods_supported': ['plain', 'S256'],
                    'token_endpoint_auth_methods_supported': ['client_secret_post', 'private_key_jwt', 'client_secret_basic'],
                    'scopes_supported': ['openid', 'offline_access', 'rokorag.search'],
                    'jwks_uri': 'https://chatgpt.example.com/keys'})
            return httpx.Response(400, json={'error': 'invalid_grant'})
        with patch.dict(os.environ, {}):
            app = create_server(Settings('http://rokorag', issuer='https://chatgpt.example.com')).streamable_http_app()
            with TestClient(app, base_url='http://localhost') as client:
                challenge = client.get('/mcp')
                self.assertEqual(challenge.status_code, 401)
                self.assertIn('resource_metadata="https://chatgpt.example.com/.well-known/oauth-protected-resource/mcp"',
                              challenge.headers['www-authenticate'])
                with patch.object(oauth.httpx, 'AsyncClient', side_effect=lambda **kw: real_client(transport=httpx.MockTransport(backend), **kw)):
                    prm = client.get('/.well-known/oauth-protected-resource/mcp').json()
                    self.assertEqual(prm['authorization_servers'], ['https://chatgpt.example.com'])
                    self.assertEqual(prm['resource'], 'https://chatgpt.example.com/mcp')
                    response = client.get('/.well-known/oauth-authorization-server')
                    self.assertEqual(response.status_code, 200)
                    metadata = response.json()
                    self.assertEqual(metadata['issuer'], 'https://chatgpt.example.com/')
                    self.assertEqual(metadata['authorization_endpoint'], 'https://chatgpt.example.com/oauth/authorize')
                    self.assertEqual(metadata['token_endpoint'], 'https://chatgpt.example.com/oauth/token')
                    self.assertEqual(metadata['registration_endpoint'], 'https://chatgpt.example.com/oauth/register')
                    self.assertNotIn('jwks_uri', metadata)
                    self.assertEqual(metadata['token_endpoint_auth_methods_supported'], ['none'])
                    self.assertEqual(metadata['scopes_supported'], ['rokorag.search', 'offline_access'])
                    self.assertEqual(metadata['code_challenge_methods_supported'], ['S256'])
                    openid = client.get('/.well-known/openid-configuration')
                    self.assertEqual(openid.status_code, 200)
                    self.assertEqual(openid.json(), metadata)
                    response = client.post('/oauth/token', data={'code': 'synthetic', 'code_verifier': 'wrong'})
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()['error'], 'invalid_grant')
                    self.assertEqual(response.headers['cache-control'], 'no-store')
                    count = len(requests)
                    self.assertEqual(client.post('/oauth/token', json={}).status_code, 415)
                    self.assertEqual(client.post('/oauth/register', content=b'x'*32769).status_code, 413)
                    self.assertEqual(len(requests), count)
