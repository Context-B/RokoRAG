import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from console.services.oidc_auth_service import Principal
from shared.audit_context import AuditContext
from unittest.mock import AsyncMock, Mock, MagicMock, patch
from contextlib import nullcontext
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from starlette.responses import Response
from starlette.testclient import TestClient

from shared import direct_mcp as direct
from shared.chat_configuration import chat_configuration
from shared.chat_providers import authorization_response
from mcp_service.direct import DirectAccess
from mcp_service.config import Settings
from mcp_service.server import create_server
from scripts.deployment.docker_operations import render
from tests.test_swarm_deploy import configuration
from tests.test_ingress import profile

ORIGIN = 'https://rokorag.example.com'


def approved(**kwargs):
    return dict(id=uuid4().hex, generation=uuid4().hex, name='Desktop', enabled=True,
                redirectUris=['http://127.0.0.1:4000/callback'], **kwargs)


@pytest.mark.parametrize('url', ['http://example.com/callback', 'http://localhost/callback',
    'https://user:password@example.com/callback', 'https://example.com/callback?query=1',
    'https://example.com/callback#fragment', 'https://example.com:bad/callback',
    'https://example.com:65536/callback', 'https://example.com/white space'])
def test_callback_rejects_unsafe_addresses(url):
    """
    GIVEN direct MCP with the supplied URL cases.
    WHEN pytest.raises() runs.
    THEN callback rejects unsafe addresses.
    """
    with pytest.raises(ValueError):
        direct.callback(url)


def test_loopback_port_exception_is_explicit_and_limited():
    """
    GIVEN the direct MCP case configured with original.
    WHEN direct.callback_matches() runs.
    THEN loopback port exception is explicit and limited.
    """
    original = 'http://127.0.0.1:4000/callback'
    assert direct.callback_matches(original, original)
    assert not direct.callback_matches(original, 'http://127.0.0.1:5000/callback')
    assert direct.callback_matches(original, 'http://127.0.0.1:5000/callback', True)
    for other in ['https://127.0.0.1:5000/callback', 'http://127.0.0.2:5000/callback',
                  'http://127.0.0.1:5000/other', 'http://localhost:5000/callback']:
        assert not direct.callback_matches(original, other, True)
    assert not direct.callback_matches('https://example.com:4000/callback', 'https://example.com:5000/callback', True)


def test_registration_store_rejects_ambiguous_callbacks_and_concurrent_edits():
    """
    GIVEN the direct MCP case configured with store and first.
    WHEN pytest.raises() runs.
    THEN registration store rejects ambiguous callbacks and concurrent edits.
    """
    store = direct.DirectMcpStore('unused')
    store.query = Mock(return_value=[{'revision': 2}])
    first = approved()
    second = approved()
    with pytest.raises(ValueError, match='only one'):
        store.save(True, [first, second], 1)
    store.query.assert_not_called()
    store.save(True, [first], 1)
    assert store.query.call_args.args[1][2] == 1
    store.query.return_value = []
    with pytest.raises(ValueError, match='another session'):
        store.save(False, [first], 1)


def test_lease_expiry_revision_and_disable_fail_closed(tmp_path, monkeypatch):
    """
    GIVEN the direct MCP case configured with path.
    WHEN direct.read_lease() runs.
    THEN direct.read_lease()['origin'] equals ORIGIN and direct.active_configuration()
      equals state.
    """
    monkeypatch.setenv('ROKORAG_DATABASE_URL', 'unused')
    path = tmp_path / 'direct.json'
    monkeypatch.setenv('ROKORAG_DIRECT_RUNTIME_FILE', str(path))
    monkeypatch.setenv('ROKORAG_DIRECT_ORIGIN', ORIGIN)
    config = dict(mode='native_single_user', issuer=ORIGIN, approvedClients=json.dumps([approved()]))
    direct.publish(path, config, 5)
    assert direct.read_lease()['origin'] == ORIGIN
    state = dict(enabled=True, ready=True, revision=5)
    with patch.object(direct.DirectMcpStore, 'get', return_value=state):
        assert direct.active_configuration() == state
        state['revision'] = 6
        with pytest.raises(ValueError):
            direct.active_configuration()
        state.update(revision=5, enabled=False)
        with pytest.raises(ValueError):
            direct.active_configuration()
    with patch('shared.direct_mcp.time.time', return_value=time.time() + 60):
        assert direct.read_lease() == {}
    direct.publish(path)
    assert direct.read_lease()['origin'] == ''


@pytest.mark.parametrize('lease,backend,status', [({}, None, 503), ({'origin': ''}, None, 404),
    ({'origin': ORIGIN}, 404, 404), ({'origin': ORIGIN}, 503, 503), ({'origin': ORIGIN}, 200, 204)])
def test_every_direct_route_requires_live_acknowledgement(lease, backend, status):
    """
    GIVEN direct MCP with the supplied lease, backend, status cases.
    WHEN client.get() runs.
    THEN every direct route requires live acknowledgement.
    """
    settings = SimpleNamespace(issuer=ORIGIN, backend_url='http://backend')
    async def inner(scope, receive, send):
        if scope['type'] == 'lifespan':
            while True:
                event = await receive()
                await send({'type': event['type'] + '.complete'})
                if event['type'] == 'lifespan.shutdown':
                    return
        await Response(status_code=204)(scope, receive, send)
    mock = AsyncMock()
    mock.__aenter__.return_value = mock
    mock.get.return_value = httpx.Response(backend or 503, json={'ready': True, 'origin': ORIGIN})
    with patch('mcp_service.direct.read_lease', return_value=lease), \
            patch('mcp_service.direct.httpx.AsyncClient', return_value=mock), \
            TestClient(DirectAccess(inner, settings)) as client:
        for route in ['/mcp', '/oauth/token', '/.well-known/oauth-authorization-server', '/d/test', '/documents/login']:
            assert client.get(route).status_code == status
        assert client.get('/healthz').status_code == 204


def test_authorization_response_only_returns_to_approved_callback():
    """
    GIVEN the direct MCP case configured with item.
    WHEN authorization_response() runs.
    THEN authorization response only returns to approved callback.
    """
    item = approved()
    response = dict(status=302, text='', contentType='text/plain', location=item['redirectUris'][0] + '?code=test&state=test')
    assert authorization_response(response, ORIGIN, direct.approved_callbacks([item])).status_code == 302
    response['location'] = 'http://127.0.0.1:5000/callback?code=test'
    with pytest.raises(ValueError):
        authorization_response(response, ORIGIN, direct.approved_callbacks([item]))
    item['allowVariableLoopbackPort'] = True
    assert authorization_response(response, ORIGIN, direct.approved_callbacks([item])).status_code == 302
    response['location'] = 'https://evil.example/callback?code=test'
    with pytest.raises(ValueError):
        authorization_response(response, ORIGIN, direct.approved_callbacks([item]))


def test_render_uses_only_existing_https_gateway_and_separate_provider(tmp_path):
    """
    GIVEN the direct MCP fixtures used by this case.
    WHEN render() runs.
    THEN render uses only existing HTTPS gateway and separate provider.
    """
    config = configuration()
    config.update(native_agent=True, ingress=profile())
    config['settings'].update(MCP_ENABLED='true', ROKORAG_CHAT_LOCAL_PORT='7447', ROKORAG_CLAUDE_LOCAL_PORT='7448')
    with patch('scripts.deployment.ingress_render.directory', return_value=tmp_path):
        stack, builds, _ = render(config)
    service = stack['services']['mcp-direct']
    assert 'ports' not in service
    assert builds['mcp-direct']['dockerfile'] == 'deployment/Dockerfile.mcp'
    assert service['environment']['ROKORAG_CHAT_PROVIDER'] == 'direct'
    assert service['environment']['ROKORAG_CHAT_RESOURCE'] == ORIGIN + '/mcp'
    labels = service['deploy']['labels']
    assert labels['traefik.http.routers.mcp-direct.entrypoints'] == 'websecure'
    assert labels['traefik.http.routers.mcp-direct.tls'] == 'true'
    for path in ['/mcp', '/oauth/token', '/d/', '/documents/']:
        assert path in labels['traefik.http.routers.mcp-direct.rule']
    assert chat_configuration(config)['direct']['mode'] == 'disabled'
    config['settings']['MCP_ENABLED'] = 'false'
    with patch('scripts.deployment.ingress_render.directory', return_value=tmp_path):
        assert 'mcp-direct' not in render(config)[0]['services']


def test_direct_citations_use_own_origin_and_require_active_endpoint(monkeypatch):
    """
    GIVEN the direct MCP fixtures used by this case.
    WHEN citation_origin() runs.
    THEN citation_origin() equals ORIGIN and citation_origin() equals
      'https://tunnel.example.com'.
    """
    from app.services.source_document_service import citation_origin
    monkeypatch.setenv('ROKORAG_DIRECT_ORIGIN', ORIGIN)
    with patch('app.services.source_document_service.SourceDocumentSettings') as settings, \
            patch('app.services.source_document_service.browser', return_value={'supported': True}), \
            patch('shared.direct_mcp.active_configuration') as active:
        settings.return_value.get.side_effect = lambda: dict(enabled=True, effective_origin='https://tunnel.example.com')
        assert citation_origin('direct') == ORIGIN
        assert citation_origin('claude') == 'https://tunnel.example.com'
        active.side_effect = ValueError('disabled')
        assert citation_origin('direct') is None


def test_console_saves_explicit_callback_policy(monkeypatch):
    """
    GIVEN the direct MCP case configured with app and administrator.
    WHEN the client sends POST /admin/chat-clients/direct.
    THEN console saves explicit callback policy.
    """
    from console.direct_mcp import router
    monkeypatch.setenv('ROKORAG_DIRECT_ORIGIN', ORIGIN)
    app = FastAPI()
    app.include_router(router)
    administrator = False
    @app.middleware('http')
    async def identity(request, call_next):
        request.state.principal = SimpleNamespace(is_pipeline_administrator=administrator)
        request.state.audit_context = AuditContext.unavailable()
        return await call_next(request)
    store = Mock()
    store.get.return_value = dict(enabled=False, ready=False, clients=[], revision=1)
    with patch('shared.audit_operations.record_sync'), patch('console.direct_mcp.DirectMcpStore', return_value=store), TestClient(app) as client:
        administrator = True
        response = client.get('/admin/chat-clients/direct')
        assert response.status_code == 200
        assert ORIGIN + '/mcp' in response.text
        response = client.post('/admin/chat-clients/direct', data=dict(action='save-client', name='Desktop',
            callbacks=' http://127.0.0.1:4000/callback ', enabled='on', revision='1'))
        assert response.status_code == 200
        saved = store.save.call_args.args[1][0]
        assert saved['allowVariableLoopbackPort'] is False
        assert saved['redirectUris'] == ['http://127.0.0.1:4000/callback']


@pytest.fixture
def direct_console(monkeypatch):
    from console.direct_mcp import router
    from console.main import require_identity_setup
    monkeypatch.setenv('ROKORAG_DIRECT_ORIGIN', ORIGIN)
    monkeypatch.setenv('MCP_IDENTITY_MODE', 'native_single_user')
    app = FastAPI()
    app.include_router(router)
    app.middleware('http')(require_identity_setup)
    store = Mock()
    store.get.return_value = dict(enabled=True, ready=True, clients=[], revision=1)
    bootstrap = Mock()
    bootstrap.get_state.return_value = SimpleNamespace(identity_mode='local', setup_required=False)
    auth = Mock()
    auth.authenticate.return_value = Principal('test', 'test', None, frozenset({'rokorag-pipeline-admin'}), 'https://identity.test', '12345678-1234-1234-1234-123456789abc')
    auth.csrf_is_valid.return_value = True
    with patch('shared.audit_operations.record_sync'), patch('console.direct_mcp.DirectMcpStore', return_value=store), \
            patch('console.main.identity_bootstrap_service', return_value=bootstrap), \
            patch('console.main.oidc_auth_service', return_value=auth), \
            patch('console.chat_clients._post_chat', return_value=(200, {'connections': [], 'legacyApproval': False})), TestClient(app) as client:
        yield client, store, bootstrap.get_state.return_value, auth


def test_authenticated_administrator_can_view_and_save(direct_console):
    """
    GIVEN the direct MCP fixtures used by this case.
    WHEN the client sends GET /admin/chat-clients/direct.
    THEN client.get('/admin/chat-clients/direct').status_code equals 200 and 'Saved.'
      appears in response.text.
    """
    client, store, _, auth = direct_console
    assert client.get('/admin/chat-clients/direct').status_code == 200
    response = client.post('/admin/chat-clients/direct', data={'action': 'toggle', 'enabled': 'on', 'revision': '1'})
    assert 'Saved.' in response.text
    store.save.assert_called_once()
    assert auth.authenticate.called


def test_authenticated_console_preserves_login_role_and_csrf_rules(direct_console):
    """
    GIVEN the direct MCP fixtures used by this case.
    WHEN the client sends POST /admin/chat-clients/direct.
    THEN authenticated console preserves login role and CSRF rules.
    """
    client, store, state, auth = direct_console
    state.identity_mode = 'local'
    auth.authenticate.return_value = None
    response = client.get('/admin/chat-clients/direct', follow_redirects=False)
    assert response.status_code == 303
    assert response.headers['location'].startswith('/auth/login')
    response = client.post('/admin/chat-clients/direct', headers={'HX-Request': 'true'})
    assert response.headers['hx-redirect'].startswith('/auth/login')
    auth.authenticate.return_value = Principal('test', 'test', None, frozenset(), 'https://identity.test', '12345678-1234-1234-1234-123456789abc')
    response = client.get('/admin/chat-clients/direct')
    assert response.status_code == 403
    assert 'text/html' in response.headers['content-type']
    assert 'Return to dashboard' in response.text
    assert 'href="/auth/logout"' in response.text
    assert response.headers['x-rokorag-console-error'] == 'true'
    auth.authenticate.return_value = Principal('test', 'test', None, frozenset({'rokorag-pipeline-admin'}), 'https://identity.test', '12345678-1234-1234-1234-123456789abc')
    auth.csrf_is_valid.return_value = False
    response = client.post('/admin/chat-clients/direct', data={'action': 'toggle', 'revision': '1'}, headers={'HX-Request': 'true'})
    assert response.status_code == 403
    assert 'Reload page' in response.text
    assert 'No changes were made' in response.text
    store.save.assert_not_called()
    auth.csrf_is_valid.return_value = True
    response = client.post('/admin/chat-clients/direct', data={'action': 'toggle', 'revision': '1'})
    assert 'Saved.' in response.text


def test_direct_save_errors_preserve_safe_entries(direct_console):
    """
    GIVEN the direct MCP fixtures used by this case.
    WHEN the client sends POST /admin/chat-clients/direct.
    THEN 'Settings could not be saved' appears in response.text and 'My desktop' appears
      in response.text.
    """
    from shared.model_sources import ModelSourceError
    client, store, _, _ = direct_console
    store.save.side_effect = ModelSourceError('private database exception')
    response = client.post('/admin/chat-clients/direct', data=dict(action='save-client', name='My desktop',
        callbacks='http://127.0.0.1:1234/callback', enabled='on', revision='1', code='SECRET-CODE'))
    assert 'Settings could not be saved' in response.text
    assert 'My desktop' in response.text
    assert 'http://127.0.0.1:1234/callback' in response.text
    assert 'data-unsaved="true"' in response.text
    assert 'SECRET-CODE' not in response.text
    assert 'private database exception' not in response.text
    assert 'Saved.' not in response.text
    assert '<h1' in response.text


def test_direct_load_and_approval_errors_offer_recovery(direct_console):
    """
    GIVEN the direct MCP fixtures used by this case.
    WHEN the client sends GET /admin/chat-clients/direct.
    THEN 'Unable to load direct-access settings' appears in response.text and 'Reload
      direct-access settings' appears in response.text.
    """
    from shared.model_sources import ModelSourceError
    client, store, _, _ = direct_console
    store.get.side_effect = ModelSourceError('database down')
    response = client.get('/admin/chat-clients/direct')
    assert 'Unable to load direct-access settings' in response.text
    assert 'Reload direct-access settings' in response.text
    assert 'Chat clients' in response.text
    store.get.side_effect = None


def test_direct_page_separates_sso_from_owner_approval(direct_console, monkeypatch):
    """
    GIVEN the direct MCP case configured with page.
    WHEN the client sends POST /admin/chat-clients/direct.
    THEN 'No approval code is needed' appears in page and 'name="code"' is absent from
      page.
    """
    client, _, _, _ = direct_console
    page = client.get('/admin/chat-clients/direct').text
    assert 'No approval code is needed' in page
    assert 'name="code"' not in page
    monkeypatch.setenv('MCP_IDENTITY_MODE', 'entra')
    with patch('console.chat_clients._post_chat') as native:
        response = client.get('/admin/chat-clients/direct')
        assert 'Organizational sign-in (SSO)' in response.text
        assert 'Authorize a new client' not in response.text
        assert 'Authorized connections' not in response.text
        assert 'Entra client application UUID' in response.text
        assert 'Integration settings (advanced)' in response.text
        assert '<code id="direct-url"' in response.text
        native.assert_not_called()
        response = client.post('/admin/chat-clients/direct', data={'action': 'approve', 'code': 'A' * 32, 'confirm': 'on'})
        assert 'Unknown action.' in response.text
        native.assert_not_called()


def test_direct_connection_management_and_migration_notice(direct_console):
    """
    GIVEN the direct MCP case configured with identifier and listing.
    WHEN the client sends POST /admin/chat-clients/direct.
    THEN 'My laptop' appears in response.text and 'Revoke access' appears in
      response.text.
    """
    client, _, _, _ = direct_console
    identifier = uuid4().hex
    listing = dict(connections=[dict(id=identifier, name='My laptop', authorizedAt='2026-10-27T12:00:00Z')], legacyApproval=True)
    with patch('console.chat_clients._post_chat', return_value=(200, listing)) as native:
        response = client.get('/admin/chat-clients/direct')
        assert 'My laptop' in response.text
        assert 'Revoke access' in response.text
        assert 'shared Direct HTTPS approval has been retired' in response.text
        assert 'client_id' not in listing['connections'][0]
    with patch('console.chat_clients._post_chat', side_effect=[(200, {'changed': True}), (200, listing)]) as native:
        response = client.post('/admin/chat-clients/direct', data={'action': 'rename-connection', 'connection_id': identifier, 'name': ' Laptop '})
        assert 'Connection renamed.' in response.text
        assert native.call_args_list[0].args[1] == dict(operation='rename', id=identifier, name='Laptop')
    with patch('console.chat_clients._post_chat', side_effect=[(200, {'changed': True}), (200, dict(connections=[]))]) as native:
        response = client.post('/admin/chat-clients/direct', data={'action': 'revoke-connection', 'connection_id': identifier})
        assert 'Access revoked for this connection.' in response.text
        assert native.call_args_list[0].args[1] == dict(operation='revoke', id=identifier, name=None)
    with patch('console.chat_clients._post_chat', return_value=(503, {})):
        response = client.post('/admin/chat-clients/direct', data={'action': 'revoke-connection', 'connection_id': identifier})
        assert 'The connection was not changed' in response.text
        assert 'Access revoked' not in response.text


def test_direct_status_distinguishes_pending_failure_and_stale_heartbeat(direct_console):
    """
    GIVEN the direct MCP case configured with state.
    WHEN the client sends GET /admin/chat-clients/direct/status.
    THEN the expected value equals 'Enabled' and the expected value equals 'Applying
      changes'.
    """
    from datetime import datetime, timezone, timedelta
    client, store, _, _ = direct_console
    state = store.get.return_value
    assert client.get('/admin/chat-clients/direct/status').json()['title'] == 'Enabled'
    state.update(ready=False, runtime_revision=None, runtime_heartbeat=None)
    assert client.get('/admin/chat-clients/direct/status').json()['title'] == 'Applying changes'
    state['runtime_message'] = 'Native configuration could not be applied.'
    response = client.get('/admin/chat-clients/direct/status')
    assert response.json()['title'] == 'Unable to confirm access'
    assert response.headers['cache-control'] == 'no-store'
    state.update(runtime_message='', runtime_heartbeat=datetime.now(timezone.utc) - timedelta(seconds=60))
    assert 'stopped reporting' in client.get('/admin/chat-clients/direct/status').json()['detail']
    state['enabled'] = False
    assert client.get('/admin/chat-clients/direct/status').json()['title'] == 'Disabled'


def test_connection_api_requires_console_authorization_and_filters_native_response(request):
    """
    GIVEN the direct MCP case configured with app.
    WHEN the client sends POST /api/v1/chat/direct/connections.
    THEN connection API requires console authorization and filters native response.
    """
    request.addfinalizer(patch.stopall)
    from app.api.routes.chat_oauth import router, require_chat_administrator
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client, patch('app.services.console_storage_authorization.psycopg.connect') as connect, \
            patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
        connect.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = None
        assert client.post('/api/v1/chat/direct/connections', json={'operation': 'list'}).status_code == 403
        exchange.assert_not_called()
        app.dependency_overrides[require_chat_administrator] = lambda: None
        from shared.audit_context import AuditContext
        authorize_patch = patch('app.api.audited_admin_route.require_chat_administrator', return_value=AuditContext.unavailable())
        audit_patch = patch('app.api.audited_admin_route.record', new_callable=AsyncMock)
        authorize_patch.start()
        audit_patch.start()
        identifier = uuid4().hex
        exchange.return_value = dict(connections=[dict(id=identifier, name='Laptop', authorizedAt='2026-10-27T12:00:00Z', clientId='private')], legacyApproval=True)
        response = client.post('/api/v1/chat/direct/connections', json={'operation': 'list'})
        assert response.status_code == 200
        assert 'private' not in response.text
        assert response.json()['legacyApproval'] is True
        assert response.headers['cache-control'] == 'no-store'
        exchange.return_value = {'changed': True}
        assert client.post('/api/v1/chat/direct/connections', json={'operation': 'revoke', 'id': identifier}).status_code == 200
        exchange.assert_called_with('POST', '/chat/direct/connections', {'operation': 'revoke', 'id': identifier, 'name': None}, limit=32768)
        exchange.reset_mock()
        assert client.post('/api/v1/chat/direct/connections', json={'operation': 'arbitrary'}).status_code == 422
        exchange.assert_not_called()


def test_direct_mcp_exposes_same_tools_and_challenges_with_own_url():
    """
    GIVEN direct MCP with own URL.
    WHEN asyncio.run() runs.
    THEN {t.name for t in asyncio.run(server.list_tools())} equals the expected value
      and response.status_code equals 401.
    """
    settings = Settings(backend_url='http://backend', issuer=ORIGIN, resource=ORIGIN + '/mcp', provider='direct')
    server = create_server(settings)
    assert {t.name for t in asyncio.run(server.list_tools())} == {'search', 'list_documents', 'get_document', 'get_source_document', 'list_collections'}
    with patch('mcp_service.direct.read_lease', return_value={'origin': ORIGIN}):
        # Cover the real MCP middleware chain; only the readiness dependency is replaced.
        client_mock = AsyncMock()
        client_mock.__aenter__.return_value = client_mock
        client_mock.get.return_value = httpx.Response(200, json={'ready': True, 'origin': ORIGIN})
        with patch('mcp_service.direct.httpx.AsyncClient', return_value=client_mock), TestClient(server.streamable_http_app(), base_url=ORIGIN) as client:
            response = client.post('/mcp', json={})
            assert response.status_code == 401
            assert ORIGIN + '/.well-known/oauth-protected-resource/mcp' in response.headers['www-authenticate']


def test_recovery_applies_changes_and_contains_direct_failure(tmp_path):
    """
    GIVEN the direct MCP case configured with defaults and base.
    WHEN recovery.synchronize() runs.
    THEN recovery applies changes and contains direct failure.
    """
    from app.services.native_recovery import NativeRecovery
    defaults = dict(mode='disabled', issuer=ORIGIN, port=7449, identityMode='native_single_user', approvedClients='[]')
    base = dict(mode='disabled', claude=dict(mode='disabled'), direct=defaults)
    connection = MagicMock()
    recovery = NativeRecovery(base, lambda: connection, str(tmp_path / 'claude.json'), True)
    recovery._synchronize = Mock(return_value=False)
    enabled = dict(defaults, mode='native_single_user')
    with patch('shared.claude_runtime.configuration_lock', return_value=nullcontext()), \
            patch('shared.claude_runtime.resolve', side_effect=lambda *args: (dict(base), None)), \
            patch('shared.claude_runtime.report'), patch('shared.claude_runtime.publish'), \
            patch('shared.direct_mcp.resolve', return_value=(enabled, 2)), \
            patch('app.services.native_recovery.configure_chat') as configure:
        recovery.synchronize(Mock())
        assert configure.call_args.args[1:] == (enabled, '/direct')
        assert json.loads((tmp_path / 'direct.json').read_text())['origin'] == ORIGIN
        configure.reset_mock()
        recovery.synchronize(Mock())
        configure.assert_not_called()
        recovery.direct_applied = None
        configure.side_effect = RuntimeError('Native unavailable')
        recovery.synchronize(Mock())
        assert json.loads((tmp_path / 'direct.json').read_text())['origin'] == ''
        assert recovery.direct_applied is None
        # The shared providers still synchronize and do not receive direct settings.
        assert 'direct' not in recovery._synchronize.call_args.args[1]


def test_browser_begin_uses_direct_origin(monkeypatch):
    """
    GIVEN the direct MCP fixtures used by this case.
    WHEN source_browser.start() runs.
    THEN browser begin uses direct origin.
    """
    from app.api.routes import source_browser
    monkeypatch.setenv('ROKORAG_DIRECT_ORIGIN', ORIGIN)
    with patch('shared.direct_mcp.active_configuration'), \
            patch.object(source_browser, 'SourceDocumentSettings') as settings, \
            patch.object(source_browser, 'browser', return_value={'session': 'A' * 64}) as browser:
        settings.return_value.get.return_value = dict(enabled=True, effective_origin='https://tunnel.example.com')
        document = uuid4()
        assert source_browser.start(document, 'direct').status_code == 303
        browser.assert_called_once_with('begin', origin=ORIGIN, document=str(document))


@pytest.mark.postgres
@pytest.mark.skipif(not os.environ.get('DIRECT_MCP_TEST_DATABASE_URL'), reason='isolated PostgreSQL required')
def test_postgres_migration_and_worker_lifecycle(tmp_path, monkeypatch):
    """
    GIVEN the direct MCP case configured with URL.
    WHEN conninfo_to_dict(url)['dbname'].startswith() runs.
    THEN conninfo_to_dict(url)['dbname'].startswith() is truthy and
      store.get()['enabled'] is false or empty.
    """
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    from app.services.native_recovery import NativeRecovery
    url = os.environ['DIRECT_MCP_TEST_DATABASE_URL']
    assert conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_')
    monkeypatch.setenv('ROKORAG_DATABASE_URL', url)
    monkeypatch.setenv('ROKORAG_DIRECT_ORIGIN', ORIGIN)
    monkeypatch.setenv('ROKORAG_DIRECT_RUNTIME_FILE', str(tmp_path / 'direct.json'))
    connect = lambda: psycopg.connect(url, connect_timeout=3)
    with connect() as connection:
        connection.execute('DROP SCHEMA IF EXISTS ai CASCADE; CREATE SCHEMA ai')
        connection.execute(Path('deployment/sql/migrations/ai/017_direct_mcp.sql').read_text().split('-- migrate:down')[0])
    store = direct.DirectMcpStore(url)
    assert not store.get()['enabled']
    assert not store.get()['ready']
    store.save(True, [approved()], 1)
    defaults = dict(mode='disabled', issuer=ORIGIN, port=7449, identityMode='native_single_user', approvedClients='[]')
    base = dict(mode='disabled', claude=dict(mode='disabled'), direct=defaults)
    recovery = NativeRecovery(base, connect, str(tmp_path / 'claude.json'), True)
    recovery._synchronize = Mock(return_value=False)
    with patch('shared.claude_runtime.configuration_lock', return_value=nullcontext()), \
            patch('shared.claude_runtime.resolve', side_effect=lambda *args: (dict(base), None)), \
            patch('shared.claude_runtime.report'), patch('shared.claude_runtime.publish'), \
            patch('app.services.native_recovery.configure_chat') as configure:
        recovery.synchronize(Mock())
        assert store.get()['ready']
        assert direct.active_configuration()['revision'] == 2
        clients = store.get()['clients']
        clients[0]['enabled'] = False
        store.save(True, clients, 2)
        with pytest.raises(ValueError):
            direct.active_configuration()
        recovery.synchronize(Mock())
        assert store.get()['ready']
        assert not json.loads(configure.call_args.args[1]['approvedClients'])[0]['enabled']
        store.save(False, clients, 3)
        with pytest.raises(ValueError):
            direct.active_configuration()
        recovery.synchronize(Mock())
        assert configure.call_args.args[1]['mode'] == 'disabled'
        assert direct.read_lease()['origin'] == ''
        store.save(True, clients, 4)
        configure.side_effect = RuntimeError('Native unavailable')
        recovery.synchronize(Mock())
        assert not store.get()['ready']
        assert 'Native' in store.get()['runtime_message']


def test_retired_approval_submission_cannot_approve_or_save(direct_console):
    """
    GIVEN the direct MCP fixtures used by this case.
    WHEN the client sends POST /admin/chat-clients/direct.
    THEN retired approval submission cannot approve or save.
    """
    client, store, _, _ = direct_console
    with patch('console.chat_clients._post_chat', return_value=(200, {'connections': []})) as native:
        response = client.post('/admin/chat-clients/direct', data={'action': 'approve', 'code': 'A' * 32, 'confirm': 'on'})
    assert 'Unknown action.' in response.text
    store.save.assert_not_called()
    assert all('/api/v1/chat/approve' not in call.args[0] for call in native.call_args_list)
