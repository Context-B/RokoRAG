# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import base64
import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient
from tests.console_auth_fixtures import add_audit_context, administrator_session_row, confirmed_native_audit

from app.api.routes.chat_oauth import router
from app.services.native_configuration import configure_chat
from scripts.deployment.docker_operations import render
from mcp_service.config import Settings
from mcp_service.manager import Manager
from mcp_service.server import create_server
from shared.chat_configuration import chat_configuration
from shared.chat_providers import authorization_response, public_origin
from shared.native_enrollment import EnrollmentError as PairingError
from tests.test_swarm_deploy import configuration


ORIGIN = 'https://rokorag.example.test'


class ClaudeDeploymentTests(unittest.TestCase):
    def test_all_provider_combinations_keep_separate_chat_listeners(self):
        """
        GIVEN the Claude chat fixtures used by this case.
        WHEN render() runs.
        THEN 'mcp' in stack['services'] equals openai == 'true' and 'mcp-claude' appears
          in stack['services'].
        """
        for openai in ('true', 'false'):
            for claude in ('true', 'false'):
                with self.subTest(openai=openai, claude=claude):
                    config = configuration()
                    config['native_agent'] = True
                    config['settings'].update(MCP_ENABLED='true', MCP_OPENAI_ENABLED=openai,
                        MCP_CLAUDE_ENABLED=claude, ROKORAG_CLAUDE_ORIGIN=ORIGIN)
                    desired = chat_configuration(config)
                    stack, builds, _ = render(config)
                    self.assertEqual('mcp' in stack['services'], openai == 'true')
                    self.assertIn('mcp-claude', stack['services'])
                    self.assertTrue(desired['issuer'].endswith('.invalid'))
                    self.assertFalse(desired['publicOAuth'])
                    self.assertEqual(desired['claude']['mode'], 'native_single_user' if claude == 'true' else 'disabled')
                    if claude == 'true':
                        mcp = stack['services']['mcp-claude']
                        self.assertNotIn('ports', mcp)
                        self.assertEqual(mcp['environment']['ROKORAG_CHAT_RESOURCE'], ORIGIN + '/mcp')
                        self.assertEqual(mcp['environment']['ROKORAG_CHAT_PROVIDER'], 'claude')
                        self.assertIn('mcp-claude', builds)

    def test_both_contexts_must_report_exact_readiness(self):
        """
        GIVEN the Claude chat case configured with desired and client.
        WHEN configure_chat() runs.
        THEN both contexts must report exact readiness.
        """
        config = configuration()
        config['settings'].update(MCP_ENABLED='true', MCP_CLAUDE_ENABLED='true', ROKORAG_CLAUDE_ORIGIN=ORIGIN)
        desired = chat_configuration(config)
        client = Mock()
        client.exchange.side_effect = lambda method, path, body: (200, json.dumps(body | {'ready': True, 'localClientId': 'rokorag-api-test'}))
        configure_chat(client, desired)
        self.assertEqual(len(client.exchange.call_args_list), 2)
        self.assertEqual(client.exchange.call_args_list[0].args[1], '/controller/v1/storage-sources/chat/claude/configuration')
        client.exchange.side_effect = None
        client.exchange.return_value = (404, '{}')
        with self.assertRaises(PairingError):
            configure_chat(client, desired)

    def test_missing_settings_explicitly_disable_claude(self):
        """
        GIVEN the Claude chat fixtures used by this case.
        WHEN chat_configuration() runs.
        THEN chat_configuration(configuration())['claude']['mode'] equals 'disabled'.
        """
        self.assertEqual(chat_configuration(configuration())['claude']['mode'], 'disabled')

    def test_pending_runtime_deploys_with_a_single_writer_and_no_public_ports(self):
        """
        GIVEN Claude chat with a single writer and no public ports.
        WHEN render() runs.
        THEN services['mcp-claude']['command'] equals ['python', '-m',
          'mcp_service.claude_supervisor'] and services['mcp']['command'] equals
          ['python', '-m', 'mcp_service.openai_supervisor'].
        """
        config = configuration()
        config['native_agent'] = True
        config['settings'].update(MCP_ENABLED='true', MCP_CLAUDE_ENABLED='false', ROKORAG_CLAUDE_ORIGIN='')
        stack, _, _ = render(config)
        services = stack['services']
        self.assertEqual(services['mcp-claude']['command'], ['python', '-m', 'mcp_service.claude_supervisor'])
        self.assertEqual(services['mcp']['command'], ['python', '-m', 'mcp_service.openai_supervisor'])
        self.assertEqual(services['mcp']['environment']['ROKORAG_OPENAI_RUNTIME_FILE'], '/run/rokorag-chat/openai.json')
        for name in ('native-configuration-worker', 'mcp-claude', 'rokorag'):
            self.assertEqual(services[name]['environment']['ROKORAG_CLAUDE_RUNTIME_FILE'], '/run/rokorag-chat/claude.json')
            mount = next(m for m in services[name]['volumes'] if m['source'] == 'claude_runtime')
            self.assertEqual(mount['read_only'], name != 'native-configuration-worker')
        self.assertNotIn('ports', services['mcp-claude'])
        self.assertIn('claude_runtime', stack['volumes'])

    def test_rejects_unsafe_origin_and_shared_listener(self):
        """
        GIVEN the Claude chat fixtures used by this case.
        WHEN public_origin() runs.
        THEN ValueError is raised.
        """
        for value in ['http://example.test', 'https://user@example.test', 'https://127.0.0.1',
                      'https://example.test/path', 'https://example.test?x=1', 'https://example.test:8443']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                public_origin(value)
        config = configuration()
        config['settings'].update(MCP_CLAUDE_ENABLED='true', MCP_ENABLED='true',
            ROKORAG_CLAUDE_ORIGIN=ORIGIN, ROKORAG_CLAUDE_LOCAL_PORT='7447')
        with self.assertRaises(ValueError):
            chat_configuration(config)


class ClaudeOAuthTests(unittest.TestCase):
    def test_public_discovery_and_bounded_browser_forwarding(self):
        """
        GIVEN the Claude chat case configured with real client and requests.
        WHEN client.post() runs.
        THEN request.url.path.startswith() is true and response.status_code equals 401.
        """
        from mcp_service import oauth
        real_client = httpx.AsyncClient
        requests = []
        def backend(request):
            if request.url.path == '/personal/mode':
                return httpx.Response(200, json={'personal': False})
            requests.append(request)
            self.assertTrue(request.url.path.startswith('/api/v1/chat/claude/oauth/'))
            if request.url.path.endswith('/resource'):
                return httpx.Response(200, json={'resource': ORIGIN + '/mcp', 'authorization_servers': [ORIGIN]})
            if request.url.path.endswith('/metadata'):
                return httpx.Response(200, json={'issuer': ORIGIN + '/', 'authorization_endpoint': ORIGIN + '/oauth/authorize'})
            return httpx.Response(200, json={'status': 302, 'text': '', 'contentType': 'text/plain',
                'location': '/oauth/authorize?approval=' + 'A'*32})
        app = create_server(Settings('http://rokorag', issuer=ORIGIN, provider='claude')).streamable_http_app()
        with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client, \
                patch.object(oauth.httpx, 'AsyncClient', side_effect=lambda **kw: real_client(transport=httpx.MockTransport(backend), **kw)):
            response = client.get('/mcp')
            self.assertEqual(response.status_code, 401)
            self.assertIn(ORIGIN + '/.well-known/oauth-protected-resource/mcp', response.headers['www-authenticate'])
            self.assertEqual(client.get('/.well-known/oauth-protected-resource/mcp').json()['authorization_servers'], [ORIGIN])
            metadata = client.get('/.well-known/oauth-authorization-server').json()
            self.assertEqual(metadata['token_endpoint'], ORIGIN + '/oauth/token')
            self.assertEqual(metadata['registration_endpoint'], ORIGIN + '/oauth/register')
            response = client.get('/oauth/authorize?client_id=test&state=abc')
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.headers['location'].startswith(ORIGIN + '/oauth/authorize?'))
            self.assertEqual(response.headers['referrer-policy'], 'no-referrer')
            self.assertEqual(requests[-1].content, b'client_id=test&state=abc')
            self.assertEqual(client.get('/oauth/authorize?' + 'x'*32769).status_code, 413)
            for path in ['/api/v1/chat/approve', '/chat/revoke', '/admin/chat-clients']:
                self.assertEqual(client.post(path).status_code, 404)

    def test_redirects_cannot_escape_authorization_flow(self):
        """
        GIVEN the Claude chat fixtures used by this case.
        WHEN authorization_response() runs.
        THEN redirects cannot escape authorization flow.
        """
        for location in ['https://evil.test', '//evil.test', '/admin',
                         'https://claude.ai.evil.test/api/mcp/auth_callback',
                         'https://claude.ai/api/mcp/auth_callback#fragment', '/oauth/authorize?x=1\r\nInjected:1']:
            with self.subTest(location=location), self.assertRaises(ValueError):
                authorization_response(dict(status=302, text='', location=location, contentType='text/plain'), ORIGIN)

    def test_backend_selects_fixed_native_context(self):
        """
        GIVEN the Claude chat case configured with app.
        WHEN the client sends POST /api/v1/chat/claude/oauth/token.
        THEN backend selects fixed native context.
        """
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client, patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            exchange.return_value = {'status': 400, 'body': {'error': 'invalid_grant'}}
            response = client.post('/api/v1/chat/claude/oauth/token', content='code=synthetic')
            self.assertEqual(response.status_code, 400)
            self.assertEqual(exchange.call_args.args[1], '/chat/claude/oauth')
            exchange.reset_mock()
            for path in ['/api/v1/chat/evil/oauth/token', '/api/v1/chat/claude/oauth/approve', '/api/v1/chat/oauth/authorize']:
                self.assertEqual(client.post(path).status_code, 404)
            exchange.assert_not_called()


class CloudflareManagerTests(unittest.TestCase):
    def item(self):
        return dict(id=uuid4(), provider='claude', name='Claude', tunnel_id=str(uuid4()),
            public_origin=ORIGIN, credential_id=uuid4(), credential_endpoint='https://api.cloudflare.com',
            enabled=True, revision=1, credential_revision=0, credential_updating=False,
            test_requested=0, test_completed=0)

    def test_token_is_only_in_child_environment_and_bound_to_tunnel(self):
        """
        GIVEN the Claude chat case configured with item and secret.
        WHEN manager.start() runs.
        THEN token is only in child environment and bound to tunnel.
        """
        item = self.item()
        secret = base64.b64encode(json.dumps({'t': item['tunnel_id'], 'a': 'account', 's': 'synthetic'}).encode()).decode()
        credentials = Mock()
        credentials.resolve.return_value = secret
        manager = Manager(Mock(), credentials)
        captured = {}
        def launch(command, **kwargs):
            import io
            captured.update(command=command, env=dict(kwargs['env']))
            return Mock(stdout=io.BytesIO(b''))
        with patch('mcp_service.manager.shutil.which', return_value='/usr/local/bin/cloudflared'), \
                patch('mcp_service.manager.subprocess.Popen', side_effect=launch):
            manager.start(item, (1, 0, 0), False)
            self.assertNotIn(secret, ' '.join(captured['command']))
            self.assertEqual(captured['env']['TUNNEL_TOKEN'], secret)
            protocol_index = captured['command'].index('--protocol')
            self.assertEqual(captured['command'][protocol_index + 1], 'http2')
            self.assertNotIn('CONTROL_PLANE_API_KEY', captured['env'])
            item['tunnel_id'] = str(uuid4())
            with self.assertRaises(ValueError):
                manager.start(item, (1, 0, 0), False)

    def test_global_gate_and_pending_tunnel(self):
        """
        GIVEN the Claude chat case configured with item and store.
        WHEN manager.tick() runs.
        THEN start receives no calls and store.report.call_args.args[1] equals
          'disabled'.
        """
        item = self.item()
        store = Mock()
        store.clients.return_value = [item]
        manager = Manager(store, Mock())
        for env in ({'MCP_ENABLED': 'false'},):
            with patch.dict(os.environ, env, clear=True), patch.object(Path, 'touch'), patch.object(manager, 'start') as start:
                manager.tick()
                start.assert_not_called()
                self.assertEqual(store.report.call_args.args[1], 'disabled')
        item['public_origin'] = ''
        with patch.dict(os.environ, {'MCP_ENABLED': 'true', 'MCP_CLAUDE_ENABLED': 'false'}, clear=True), \
                patch.object(Path, 'touch'), patch.object(manager, 'start') as start:
            manager.tick()
            start.assert_called_once()


class ClaudeConsoleTests(unittest.TestCase):
    def test_identity_form_displays_deployment_mode_without_switch_control(self):
        """
        GIVEN the Claude chat case configured with app.
        WHEN the client sends POST /admin/chat-clients/identity.
        THEN response.status_code equals 200 and 'MCP_IDENTITY_MODE' appears in
          response.text.
        """
        from console import chat_clients as ui
        app = FastAPI()
        app.include_router(ui.router)
        with TestClient(app) as client, patch.object(ui, '_post_chat', return_value=(200, {
                'mode': 'native_single_user', 'tenantId': '11111111-1111-1111-1111-111111111111',
                'clientId': '22222222-2222-2222-2222-222222222222'})) as post:
            response = client.get('/admin/chat-clients/identity')
            self.assertEqual(response.status_code, 200)
            self.assertIn('MCP_IDENTITY_MODE', response.text)
            self.assertNotIn('<select name="mode"', response.text)
            self.assertIn('name="mode" value="entra"', response.text)
            self.assertIn('<fieldset disabled', response.text)
            self.assertIn('value="11111111-1111-1111-1111-111111111111"', response.text)
            rejected = client.post('/admin/chat-clients/identity', data={'mode': 'native_single_user'})
            self.assertEqual(rejected.status_code, 200)
            self.assertIn('read-only while Single Windows user is active', rejected.text)
            self.assertEqual(post.call_count, 2)

    def test_identity_form_allows_provider_details_only_in_enterprise_mode(self):
        """
        GIVEN the Claude chat case configured with app.
        WHEN the client sends POST /admin/chat-clients/identity.
        THEN identity form allows provider details only in enterprise mode.
        """
        from console import chat_clients as ui
        app = FastAPI()
        app.include_router(ui.router)
        settings = {'mode': 'entra', 'tenantId': '11111111-1111-1111-1111-111111111111',
                    'clientId': '22222222-2222-2222-2222-222222222222', 'sidCacheMinutes': 30}
        with TestClient(app) as client, patch.object(ui, '_post_chat', return_value=(200, settings)) as post:
            response = client.get('/admin/chat-clients/identity')
            self.assertNotIn('<fieldset disabled', response.text)
            response = client.post('/admin/chat-clients/identity', data={**settings, 'secret': 'synthetic-secret'})
            self.assertEqual(response.status_code, 200)
            self.assertIn('Identity provider details saved', response.text)
            self.assertNotIn('synthetic-secret', response.text)
            self.assertEqual(post.call_count, 3)
            self.assertTrue(post.call_args.args[0].endswith('/api/v1/chat/identity/configure'))

    def test_form_renders_provider_and_never_returns_submitted_secret(self):
        """
        GIVEN a Claude connection with a new tunnel key.
        WHEN an administrator opens the form and submits the credentials.
        THEN the form identifies Claude, forwards the key to native storage, and never
          echoes it.
        """
        from console import chat_clients as ui
        app = FastAPI()
        add_audit_context(app)
        app.include_router(ui.router)
        store = Mock()
        store.clients.return_value = []
        store.list_sources.return_value = []
        from shared.chat_clients import ChatClientStore
        store.validate.side_effect = ChatClientStore.validate
        store.credential_update.return_value.__enter__ = Mock()
        store.credential_update.return_value.__exit__ = Mock()
        store.get.return_value = dict(id='', provider='claude', name='Claude', enabled=True, tunnel_id='')
        with TestClient(app) as client, patch.object(ui, 'ChatClientStore', return_value=store), \
                patch.object(ui, 'ProviderCredentialClient') as native, \
                patch('console.chat_wizard.SetupStore', return_value=store), \
                patch.dict(os.environ, MCP_CLAUDE_ENABLED='true', ROKORAG_CLAUDE_ORIGIN=ORIGIN):
            response = client.get('/admin/chat-clients/new?provider=claude')
            self.assertEqual(response.status_code, 200)
            self.assertIn('name="provider" value="claude"', response.text)
            self.assertIn('Connect Cloudflare tunnel', response.text)
            response = client.post('/admin/chat-clients', data=dict(provider='claude', name='Claude',
                public_origin=ORIGIN, tunnel_id=str(uuid4()), credential='new', api_key='synthetic-secret'))
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('synthetic-secret', response.text)
            self.assertEqual(native.return_value.store.call_args.args[1], 'https://api.cloudflare.com')
            self.assertEqual(store.save_client.call_args.args[0]['provider'], 'claude')

    def test_revoke_requires_admin_and_csrf_then_routes_to_selected_provider(self):
        """
        GIVEN revocation requests with missing or invalid session roles or CSRF values.
        WHEN the requests reach the chat revocation endpoint.
        THEN only a pipeline administrator with valid CSRF can revoke access for the
          selected provider.
        """
        app = FastAPI()
        app.include_router(router)
        connection = Mock()
        connection.execute.return_value.fetchone.return_value = None
        with TestClient(app) as client, confirmed_native_audit(), patch('app.services.console_storage_authorization.psycopg.connect') as connect, \
                patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            connect.return_value.__enter__.return_value = connection
            self.assertEqual(client.post('/api/v1/chat/revoke', json={'provider': 'claude'}).status_code, 403)
            exchange.assert_not_called()
            headers = {'X-RokoRAG-Console-Session': 'session', 'X-RokoRAG-Console-CSRF': 'csrf'}
            for roles, csrf in [(['reader'], 'csrf'), (['rokorag-pipeline-admin'], 'wrong'), (['rokorag-pipeline-admin'], '')]:
                connection.execute.return_value.fetchone.return_value = administrator_session_row(roles)
                denied = client.post('/api/v1/chat/revoke', json={'provider': 'claude'},
                                     headers={**headers, 'X-RokoRAG-Console-CSRF': csrf})
                self.assertEqual(denied.status_code, 403)
                exchange.assert_not_called()
            connection.execute.return_value.fetchone.return_value = administrator_session_row(['rokorag-pipeline-admin'])
            exchange.return_value = {'revoked': True}
            self.assertEqual(client.post('/api/v1/chat/revoke', json={'provider': 'claude'}, headers=headers).status_code, 200)
            exchange.assert_called_once_with('POST', '/chat/claude/revoke', {}, limit=4096)
            exchange.reset_mock()
            self.assertEqual(client.post('/api/v1/chat/revoke', json={'provider': 'all'}, headers=headers).status_code, 200)
            self.assertEqual([c.args[1] for c in exchange.call_args_list], ['/chat/revoke', '/chat/claude/revoke', '/chat/direct/revoke'])
