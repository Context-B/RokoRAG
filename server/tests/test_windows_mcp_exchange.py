"""Exercise both production forwarding layers; only the paired Native call is mocked."""
import json
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient
from app.api.routes.chat_oauth import router
from mcp_service.config import Settings
from mcp_service.server import create_server


class WindowsMcpExchangeTests(unittest.TestCase):
    def test_exchange_crosses_mcp_and_backend_without_bearer_or_identity_claims(self):
        """
        GIVEN the Windows MCP exchange case configured with origin and backend.
        WHEN the client sends POST /oauth/windows.
        THEN response.status_code equals status and response.json() equals result.
        """
        origin = 'https://rag.example.test'
        backend = FastAPI()
        backend.include_router(router)
        real_client = httpx.AsyncClient
        transport = httpx.ASGITransport(app=backend)
        payload = {'resource': origin + '/mcp', 'session': 'A'*64, 'blob': 'synthetic-SSPI', 'proof': ''}
        for provider in ('claude', 'direct'):
            app = create_server(Settings('http://backend', issuer=origin, provider=provider)).streamable_http_app()
            with self.subTest(provider=provider), TestClient(app, base_url=origin) as client, \
                    patch('mcp_service.personal_login.enabled', return_value=False), \
                    patch.dict(os.environ, {'ROKORAG_CLAUDE_RUNTIME_FILE': '', 'DATABASE_URL': 'postgresql://unused'}), \
                    patch('shared.direct_mcp.active_configuration', return_value={'clients': []}), \
                    patch('shared.direct_mcp.origin', return_value=origin), \
                    patch('shared.direct_mcp.DirectMcpStore.get', return_value={'enabled': True}), \
                    patch('mcp_service.direct.read_lease', return_value={'origin': origin}), \
                    patch('httpx.AsyncClient', side_effect=lambda **kw: real_client(transport=transport, **kw)), \
                    patch('app.services.native_storage_service.NativeStorageService._exchange') as native:
                for status, result in [(200, {'step': 'continue', 'session': 'A'*64, 'blob': '',
                                             'protocol': 3, 'target': 'HTTP/NATIVE-WINDOWS'}),
                                       (200, {'step': 'proof', 'nonce': 'B'*64}),
                                       (403, {'error': 'windows_authentication_failed'}),
                                       (429, {'error': 'temporarily_unavailable'})]:
                    native.return_value = {'status': status, 'body': result}
                    response = client.post('/oauth/windows', json=payload)
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.json(), result)
                    self.assertEqual(response.headers['cache-control'], 'no-store')
                    args = native.call_args.args
                    self.assertEqual(args[:2], ('POST', '/chat/' + provider + '/oauth'))
                    self.assertEqual(args[2]['operation'], 'windows')
                    self.assertEqual(json.loads(args[2]['body']), payload)
                native.reset_mock()
                self.assertEqual(client.post('/oauth/windows', content='x'*32769,
                    headers={'content-type': 'application/json'}).status_code, 413)
                self.assertEqual(client.post('/oauth/windows', content='x').status_code, 415)
                native.assert_not_called()
                self.assertEqual(client.get('/mcp').status_code, 401)

    def test_no_openai_or_arbitrary_operation(self):
        """
        GIVEN the Windows MCP exchange case configured with backend.
        WHEN client.post() runs.
        THEN client.post(path, json={}).status_code equals 404 and native receives no
          calls.
        """
        backend = FastAPI()
        backend.include_router(router)
        with TestClient(backend) as client, patch('app.services.native_storage_service.NativeStorageService._exchange') as native:
            for path in ('/api/v1/chat/oauth/windows', '/api/v1/chat/evil/oauth/windows',
                         '/api/v1/chat/claude/oauth/arbitrary'):
                self.assertEqual(client.post(path, json={}).status_code, 404)
            native.assert_not_called()
