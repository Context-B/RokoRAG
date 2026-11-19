# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import unittest
from unittest.mock import AsyncMock, patch

from mcp.server.auth.provider import AccessToken
from mcp.types import ListToolsRequest
from starlette.testclient import TestClient

from mcp_service.config import Settings
from mcp_service.discovery_diagnostics import DiscoveryDiagnostics
from mcp_service.server import create_server

LOGGER = 'mcp_service.discovery_diagnostics'


class DiscoveryTests(unittest.TestCase):
    def test_authenticated_wire_discovery_and_unauthorized_denial(self):
        """
        GIVEN the MCP discovery diagnostics fixtures used by this case.
        WHEN the client sends POST /mcp.
        THEN denied.status_code equals 401 and response.status_code equals 200.
        """
        for provider in ('openai', 'claude'):
            with self.subTest(provider=provider):
                server = create_server(Settings('http://rokorag', issuer='https://rokorag.example.test', provider=provider))
                token = AccessToken(token='private-token', client_id='private-client', scopes=['rokorag.search'],
                                    resource='https://rokorag.example.test/mcp')
                with patch('mcp_service.auth.NativeTokenVerifier.verify_token', new=AsyncMock(return_value=token)), \
                        self.assertLogs(LOGGER, level='INFO') as logs:
                    with TestClient(server.streamable_http_app(), base_url='http://localhost:8025') as client:
                        request = {'jsonrpc': '2.0', 'id': 'private-request-id', 'method': 'tools/list'}
                        headers = {'Accept': 'application/json, text/event-stream',
                                   'MCP-Protocol-Version': '2025-03-26'}
                        denied = client.post('/mcp', json=request, headers=headers)
                        self.assertEqual(denied.status_code, 401)
                        response = client.post('/mcp', json=request,
                            headers={**headers, 'Authorization': 'Bearer private-token'})
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual([t['name'] for t in response.json()['result']['tools']],
                                         ['search', 'list_documents', 'get_document', 'get_source_document', 'list_collections'])
                        # A second request must not produce another startup event.
                        client.post('/mcp', json=request,
                            headers={**headers, 'Authorization': 'Bearer private-token'})
                events = [json.loads(record.message.split('MCP_DISCOVERY ', 1)[1]) for record in logs.records]
                self.assertEqual([e['event'] for e in events], ['startup', 'request', 'response', 'request', 'response'])
                self.assertEqual(events[0]['tools'], ['search', 'list_documents', 'get_document', 'get_source_document', 'list_collections'])
                self.assertEqual(events[2]['tools'], events[0]['tools'])
                self.assertEqual(events[1]['exchange'], events[2]['exchange'])
                self.assertEqual(len({e['instance'] for e in events}), 1)
                self.assertEqual(len({e['fingerprint'] for e in events}), 1)
                self.assertEqual(len(events[0]['fingerprint']), 64)
                self.assertTrue(all(e['provider'] == provider for e in events))
                self.assertNotIn('private-', str(logs.output))


class DiagnosticsUnitTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_inspection_and_sdk_cache_refresh_are_not_discovery(self):
        """
        GIVEN the MCP discovery diagnostics fixtures used by this case.
        WHEN create_server() runs.
        THEN local inspection and sdk cache refresh are not discovery.
        """
        server = create_server(Settings('http://rokorag', issuer='https://rokorag.example.test'))
        with self.assertNoLogs(LOGGER, level='INFO'):
            await server.list_tools()
            await server._mcp_server.request_handlers[ListToolsRequest](None)

    async def test_failure_does_not_log_message_or_request(self):
        """
        GIVEN the MCP discovery diagnostics case configured with server and diagnostics.
        WHEN diagnostics.install() runs.
        THEN failure does not log message or request.
        """
        server = create_server(Settings('http://rokorag', issuer='https://rokorag.example.test'))
        server._mcp_server.request_handlers[ListToolsRequest] = AsyncMock(side_effect=RuntimeError('private-secret'))
        diagnostics = DiscoveryDiagnostics(server, 'claude')
        diagnostics.install()
        with self.assertLogs(LOGGER, level='INFO') as logs, self.assertRaises(RuntimeError):
            await server._mcp_server.request_handlers[ListToolsRequest](ListToolsRequest(method='tools/list'))
        self.assertIn('RuntimeError', str(logs.output))
        self.assertNotIn('private-secret', str(logs.output))

    async def test_fingerprint_stable_across_instances_and_changes_with_manifest(self):
        """
        GIVEN MCP discovery diagnostics with manifest.
        WHEN second.startup() runs.
        THEN first.fingerprint equals second.fingerprint and first.instance differs from
          second.instance.
        """
        server = create_server(Settings('http://rokorag', issuer='https://rokorag.example.test'))
        first, second = DiscoveryDiagnostics(server, 'claude'), DiscoveryDiagnostics(server, 'claude')
        await first.startup()
        await second.startup()
        self.assertEqual(first.fingerprint, second.fingerprint)
        self.assertNotEqual(first.instance, second.instance)
        @server.tool()
        def extra() -> str:
            return 'test'
        await second.startup()
        self.assertNotEqual(first.fingerprint, second.fingerprint)
