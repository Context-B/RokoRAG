# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4
import httpx
from mcp_service.config import Settings
from mcp_service.client import SearchClient, SearchBackendError
from mcp_service.auth import NativeTokenVerifier, TokenVerificationUnavailable
from mcp_service.server import create_server

class ConfigTests(unittest.TestCase):
    def test_native_mode_needs_issuer_but_no_development_sid(self):
        """
        GIVEN the MCP fixtures used by this case.
        WHEN Settings.from_env() runs.
        THEN Settings.from_env().auth_mode equals 'native_single_user' and ValueError is
          raised.
        """
        with patch.dict(os.environ, {'MCP_AUTH_MODE':'native_single_user','ROKORAG_CHAT_ISSUER':'https://auth.example.test'}, clear=True):
            self.assertEqual(Settings.from_env().auth_mode, 'native_single_user')
        for mode in ['development', 'local_ad', 'entra']:
            with patch.dict(os.environ, {'MCP_AUTH_MODE':mode}, clear=True), self.assertRaises(ValueError):
                Settings.from_env()

    def test_native_metadata_and_anonymous_challenge(self):
        """
        GIVEN the MCP case configured with server.
        WHEN the client sends GET /mcp.
        THEN client.get('/mcp').status_code equals 401 and metadata['resource'] equals
          'https://auth.example.test/mcp'.
        """
        from starlette.testclient import TestClient
        from starlette.responses import JSONResponse
        server = create_server(Settings('http://rokorag', issuer='https://auth.example.test'))
        with patch('mcp_service.oauth.forward', return_value=JSONResponse({
                'resource': 'https://auth.example.test/mcp',
                'authorization_servers': ['https://auth.example.test'],
                'scopes_supported': ['rokorag.search']})) as forward, \
                TestClient(server.streamable_http_app(), base_url='http://localhost') as client:
            self.assertEqual(client.get('/mcp').status_code, 401)
            metadata = client.get('/.well-known/oauth-protected-resource/mcp').json()
            self.assertEqual(metadata['resource'], 'https://auth.example.test/mcp')
            self.assertEqual(metadata['scopes_supported'], ['rokorag.search'])
            self.assertEqual(forward.call_args.args[2], 'resource')

    def test_chatgpt_entra_discovery_uses_native_without_local_fallback(self):
        """
        GIVEN the MCP case configured with issuer and calls.
        WHEN the client sends GET /.well-known/oauth-protected-resource/mcp.
        THEN ChatGPT entra discovery uses native without local fallback.
        """
        from starlette.testclient import TestClient
        from mcp_service import oauth
        issuer = 'https://login.microsoftonline.com/11111111-1111-1111-1111-111111111111/v2.0'
        calls = []
        def backend(request):
            calls.append(request.url.path)
            if request.url.path.endswith('/resource'):
                return httpx.Response(200, json={
                    'resource': 'https://auth.example.test/mcp',
                    'authorization_servers': [issuer],
                    'scopes_supported': ['api://22222222-2222-2222-2222-222222222222/rokorag.search']})
            return httpx.Response(200, json={
                'issuer': issuer, 'authorization_endpoint': issuer.replace('/v2.0', '/oauth2/v2.0/authorize'),
                'token_endpoint': issuer.replace('/v2.0', '/oauth2/v2.0/token')})
        real_client = httpx.AsyncClient
        app = create_server(Settings('http://rokorag', issuer='https://auth.example.test')).streamable_http_app()
        with TestClient(app, base_url='http://localhost') as client, \
                patch.object(oauth.httpx, 'AsyncClient', side_effect=lambda **kw:
                    real_client(transport=httpx.MockTransport(backend), **kw)):
            resource = client.get('/.well-known/oauth-protected-resource/mcp')
            self.assertEqual(resource.status_code, 200)
            self.assertEqual(resource.json()['authorization_servers'], [issuer])
            self.assertEqual(client.get('/.well-known/oauth-authorization-server').json()['issuer'], issuer)
            self.assertEqual(client.get('/.well-known/openid-configuration').json()['issuer'], issuer)
        self.assertEqual(calls, ['/api/v1/chat/oauth/resource', '/api/v1/chat/oauth/metadata',
                                 '/api/v1/chat/oauth/metadata'])
        failed_app = create_server(Settings('http://rokorag', issuer='https://auth.example.test')).streamable_http_app()
        with TestClient(failed_app, base_url='http://localhost') as client, \
                patch.object(oauth.httpx, 'AsyncClient', side_effect=lambda **kw:
                    real_client(transport=httpx.MockTransport(lambda _: httpx.Response(503)), **kw)):
            self.assertEqual(client.get('/.well-known/oauth-protected-resource/mcp').status_code, 503)

    def test_no_unauthenticated_configuration(self):
        """
        GIVEN the MCP fixtures used by this case.
        WHEN Settings.from_env() runs.
        THEN ValueError is raised.
        """
        for mode in ['development', 'disabled', 'none']:
            with patch.dict(os.environ, {'MCP_AUTH_MODE':mode, 'ROKORAG_CHAT_ISSUER':'https://auth.example.test'}, clear=True), self.assertRaises(ValueError):
                Settings.from_env()
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            Settings.from_env()



class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_forwarded_and_only_search_arguments_exposed(self):
        """
        GIVEN the MCP case configured with client and server.
        WHEN client.search() runs.
        THEN request.headers['Authorization'] equals 'Bearer test-token' and set()
          equals the expected value.
        """
        def handler(request):
            body=json.loads(request.content)
            self.assertEqual(request.headers['Authorization'], 'Bearer test-token')
            self.assertEqual(set(body),{'query','limit','extensions','max_tokens','max_excerpts_per_document','exclude_document_ids','collection_ids'})
            return httpx.Response(200,json={'request_id':str(uuid4()),'results':[],'truncated':False,'subject_verified':False})
        settings=Settings('http://rokorag',issuer='https://auth.example.test')
        client=SearchClient(settings,httpx.MockTransport(handler))
        result=await client.search('hello', token='test-token')
        self.assertEqual(result.results,[])
        server=create_server(settings,client)
        tools=await server.list_tools()
        self.assertEqual([t.name for t in tools],['search', 'list_documents', 'get_document', 'get_source_document', 'list_collections'])
        self.assertEqual(set(tools[0].inputSchema['properties']),{'query','limit','extensions','max_tokens','max_excerpts_per_document','exclude_document_ids','collection_ids'})
        self.assertTrue(tools[0].annotations.readOnlyHint)
        with self.assertRaises(SearchBackendError):
            await client.search('hello')

    async def test_errors_do_not_echo_backend_body(self):
        """
        GIVEN the MCP case configured with client.
        WHEN client.search() runs.
        THEN SearchBackendError is raised and 'private detail' is absent from str().
        """
        client=SearchClient(Settings('http://rokorag',issuer='https://auth.example.test'),httpx.MockTransport(lambda _:httpx.Response(503,text='private detail')))
        with self.assertRaises(SearchBackendError) as caught:await client.search('hello', token='test-token')
        self.assertNotIn('private detail',str(caught.exception))

    async def test_response_size_is_bounded(self):
        """
        GIVEN the MCP case configured with client.
        WHEN client.search() runs.
        THEN response size is bounded.
        """
        client=SearchClient(Settings('http://rokorag',issuer='https://auth.example.test'),httpx.MockTransport(lambda _:httpx.Response(200,content=b'x'*512001)))
        with self.assertRaises(SearchBackendError):await client.search('hello', token='test-token')

    async def test_connection_timeout_and_invalid_response_are_distinct(self):
        """
        GIVEN the MCP case configured with cases.
        WHEN httpx.Response() runs.
        THEN connection timeout and invalid response are distinct.
        """
        cases = [
            (httpx.ConnectError('private connection detail'), 'Cannot connect to RokoRAG'),
            (httpx.ReadTimeout('private timeout detail'), 'RokoRAG search timed out'),
            (httpx.RemoteProtocolError('private transport detail'), 'transport failed'),
            (httpx.Response(200, text='private invalid response'), 'invalid search response'),
        ]
        for outcome, expected in cases:
            with self.subTest(expected=expected):
                def handler(request):
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome
                client = SearchClient(Settings('http://rokorag',issuer='https://auth.example.test'), httpx.MockTransport(handler))
                with self.assertRaises(SearchBackendError) as caught:
                    await client.search('hello', token='test-token')
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn('private', str(caught.exception))
                if isinstance(outcome, Exception):
                    self.assertIs(caught.exception.__cause__, outcome)
                else:
                    self.assertIsInstance(caught.exception.__cause__, ValueError)

    async def test_token_dependency_failures_are_not_reported_as_invalid_tokens(self):
        """
        GIVEN the MCP case configured with verifier.
        WHEN verifier.verify_token() runs.
        THEN token dependency failures are not reported as invalid tokens.
        """
        verifier = NativeTokenVerifier(Settings('http://rokorag', issuer='https://auth.example.test'))
        with patch('mcp_service.auth.httpx.AsyncClient') as client:
            backend = client.return_value.__aenter__.return_value
            failure = httpx.ConnectError('private connection detail')
            backend.post.side_effect = failure
            with self.assertLogs('mcp_service.auth', level='WARNING'), \
                    self.assertRaises(TokenVerificationUnavailable) as raised:
                await verifier.verify_token('test-token')
            self.assertIs(raised.exception.__cause__, failure)

            backend.post.side_effect = None
            backend.post.return_value = httpx.Response(401)
            self.assertIsNone(await verifier.verify_token('test-token'))
            backend.post.return_value = httpx.Response(503)
            with self.assertRaisesRegex(TokenVerificationUnavailable, 'HTTP 503'):
                await verifier.verify_token('test-token')

    async def test_token_verifier_preserves_upstream_status_on_invalid_json(self):
        """
        GIVEN the MCP case configured with verifier.
        WHEN verifier.verify_token() runs.
        THEN token verifier preserves upstream status on invalid JSON.
        """
        verifier = NativeTokenVerifier(Settings('http://rokorag', issuer='https://auth.example.test'))
        with patch('mcp_service.auth.httpx.AsyncClient') as client:
            client.return_value.__aenter__.return_value.post.return_value = httpx.Response(200, content=b'{')
            with self.assertRaises(TokenVerificationUnavailable) as raised:
                await verifier.verify_token('test-token')
        self.assertEqual(200, raised.exception.status_code)
        self.assertIn('HTTP 200', str(raised.exception))
