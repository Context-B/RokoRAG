"""Live setup gates, recovery and public-route verification without external accounts."""
from concurrent.futures import Future
from unittest.mock import Mock, patch
from uuid import uuid4
import socket
import ssl
import os
import json
import re
import asyncio
from types import SimpleNamespace
import httpx
from starlette.requests import Request
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from console import chat_clients, chat_wizard
from shared.chat_setup import SetupStore, allowed_step, digest, observe, request_evidence
from shared.chat_setup_probe import ProbeFailure, public_addresses, verify

ORIGIN = 'https://rag.example.com'


@pytest.mark.parametrize('path', ['/mcp', '/oauth/authorize', '/oauth/token', '/oauth/register',
    '/.well-known/oauth-authorization-server', '/.well-known/openid-configuration',
    '/.well-known/oauth-protected-resource', '/.well-known/oauth-protected-resource/mcp',
    '/.well-known/rokorag-setup/11111111-1111-1111-1111-111111111111',
    '/d/11111111-1111-1111-1111-111111111111', '/documents/login', '/documents/callback',
    '/documents/approval', '/documents/session', '/documents/logout'])
def test_route_filter_allows_required_paths(path):
    """
    GIVEN chat wizard with the supplied path cases.
    WHEN the test evaluates the prepared state.
    THEN route filter allows required paths.
    """
    assert re.fullmatch(chat_wizard.CLOUDFLARE_PATH_FILTER, path)


@pytest.mark.parametrize('path', ['/', '/admin', '/healthz', '/oauth/other', '/mcp/other',
    '/.well-known/rokorag-setup/not-a-uuid', '/documents/other', '/api/v1/search'])
def test_route_filter_rejects_unrelated_paths(path):
    """
    GIVEN chat wizard with the supplied path cases.
    WHEN the test evaluates the prepared state.
    THEN route filter rejects unrelated paths.
    """
    assert not re.fullmatch(chat_wizard.CLOUDFLARE_PATH_FILTER, path)


@pytest.fixture
def row():
    return dict(id=str(uuid4()), revision=1, provider='claude', enabled=True,
                name='Claude - Cloudflare', tunnel_id=str(uuid4()),
                credential_id=str(uuid4()), credential_endpoint='https://api.cloudflare.com',
                manager_current=True, state='connected', runtime_ready=True, public_origin=ORIGIN)


@pytest.fixture
def setup(row):
    return dict(client_id=row['id'], revision=1, attempt=str(uuid4()), challenge=str(uuid4()),
                phase='authorize', status='verified', checks=[], events={},
                oauth_client='client-a', token_hash=digest('access-a'), document_hash=digest('doc-a'))


def test_gates_require_current_runtime_and_token_exchange(row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN allowed_step() runs.
    THEN allowed_step() equals 3 and allowed_step() equals 4.
    """
    assert allowed_step(row, setup) == 3
    setup['events']['approval'] = {}
    assert allowed_step(row, setup) == 3
    setup['events']['token'] = {'message': 'Issued'}
    assert allowed_step(row, setup) == 4
    assert allowed_step(dict(row, revision=2), setup) == 2
    assert allowed_step(dict(row, runtime_ready=False), setup) == 2
    assert allowed_step(dict(row, manager_current=False), setup) == 1
    assert allowed_step(dict(row, enabled=False), setup) == 1
    assert not chat_wizard.evidence(dict(row, revision=2), setup)['events']


def test_candidate_does_not_verify_until_confirmed_and_hashes_are_private(row, setup):
    """
    GIVEN the chat wizard case configured with activity.
    WHEN chat_wizard.evidence() runs.
    THEN candidate does not verify until confirmed and hashes are private.
    """
    activity = {'id': str(uuid4()), 'operation': 'tools/list', 'at': '2026-10-31T00:00:00Z', 'token_hash': digest('secret')}
    setup['events']['activity'] = activity
    result = chat_wizard.evidence(row, setup, 3)
    assert result['maximum'] == 3 and not result['checks'][0]['ok']
    assert result['activity']['id'] == activity['id']
    assert 'token_hash' not in json.dumps(result) and digest('secret') not in json.dumps(result)
    assert chat_wizard.evidence(row, dict(setup, status='complete'), 3)['activity'] is None
    setup['events'] = {'activity_confirmed': {k: v for k, v in activity.items() if k != 'token_hash'}}
    assert allowed_step(row, setup) == 4
    assert not chat_wizard.evidence(row, setup, 4)['complete_allowed']
    setup['events'].update(search={'message': 'ok'}, source={'message': 'ok'}, document={'message': 'ok'})
    assert chat_wizard.evidence(row, setup, 4)['complete_allowed']


def test_activity_confirmation_does_not_reconfigure_sign_in_or_wait_for_native(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.post() runs.
    THEN activity confirmation does not reconfigure sign in or wait for native.
    """
    client, store = ui
    payload = {'attempt': setup['attempt'], 'event': str(uuid4()), 'decision': 'accept'}
    with patch('console.personal_login.ensure_public_identity', side_effect=ValueError('Sign-in unavailable')) as configure:
        response = client.post(f'/admin/chat-clients/{row["id"]}/wizard/activity', data=payload)
    assert response.status_code == 200
    assert response.json() == {'confirmed': True}
    configure.assert_not_called()
    store.decide_activity.assert_called_once_with(row, payload['attempt'], payload['event'], True)


def test_activity_tracking_and_confirmation_actions(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.post() runs.
    THEN response.json() equals {'tracking': True} and store.begin_authorization
      receives the expected call.
    """
    client, store = ui
    response = client.post(f'/admin/chat-clients/{row["id"]}/wizard/track')
    assert response.json() == {'tracking': True}
    store.begin_authorization.assert_called_once_with(row, resume=True)
    event = str(uuid4())
    payload = {'attempt': setup['attempt'], 'event': event, 'decision': 'accept'}
    assert client.post(f'/admin/chat-clients/{row["id"]}/wizard/activity', data=payload).json() == {'confirmed': True}
    store.decide_activity.assert_called_once_with(row, setup['attempt'], event, True)
    store.decide_activity.return_value = []
    assert client.post(f'/admin/chat-clients/{row["id"]}/wizard/activity', data=payload).status_code == 409
    setup['status'] = 'failed'; store.reset_mock()
    assert client.post(f'/admin/chat-clients/{row["id"]}/wizard/track').status_code == 409
    store.begin_authorization.assert_not_called()


def fetcher(setup):
    return Mock(side_effect=[{'challenge': setup['challenge']},
        {'resource': ORIGIN + '/mcp', 'authorization_servers': [ORIGIN]},
        {'issuer': ORIGIN, 'authorization_endpoint': ORIGIN + '/oauth/authorize',
         'token_endpoint': ORIGIN + '/oauth/token', 'registration_endpoint': ORIGIN + '/oauth/register',
         'code_challenge_methods_supported': ['S256']}])


def test_public_verification_checks_installation_and_metadata(row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN verify() runs.
    THEN success and len(checks) == 3 is truthy and not success and 'this RokoRAG' in
      checks[-1]['label'] is truthy.
    """
    checks, success = verify(row, setup, fetcher(setup))
    assert success and len(checks) == 3
    fetch = Mock(return_value={'challenge': str(uuid4())})
    checks, success = verify(row, setup, fetch)
    assert not success and 'this RokoRAG' in checks[-1]['label']
    assert fetch.call_count == 1
    fetch = Mock(side_effect=[{'challenge': setup['challenge']}, {'resource': 'https://wrong.example/mcp'}])
    checks, success = verify(row, setup, fetch)
    assert not success and 'OAuth protected-resource' in checks[-1]['label']


def test_https_reader_stops_at_eof_and_does_not_follow_redirects(row, setup):
    """
    GIVEN the chat wizard case configured with payloads and responses.
    WHEN verify() runs.
    THEN HTTPS reader stops at eof and does not follow redirects.
    """
    payloads = list(fetcher(setup).side_effect)
    responses = []
    for payload in payloads:
        response = Mock(status=200)
        response.getheader.return_value = None
        response.isclosed.side_effect = [False, True]
        response.read1.return_value = json.dumps(payload).encode()
        responses.append(response)
    with patch('shared.chat_setup_probe.public_addresses', return_value=['1.1.1.1']), \
         patch('http.client.HTTPSConnection') as factory:
        factory.return_value.getresponse.side_effect = responses
        checks, success = verify(row, setup)
        assert success
        assert factory.return_value.close.call_count == 3
        assert all(response.read1.call_count == 1 for response in responses)
        factory.reset_mock()
        factory.return_value.getresponse.side_effect = [Mock(status=302)]
        checks, success = verify(row, setup)
        assert not success and '302' in checks[-1]['label']
        assert factory.return_value.request.call_count == 1


@pytest.mark.parametrize('error,expected', [
    (ssl.SSLCertVerificationError(), 'certificate'), (socket.gaierror(), 'resolved'),
    (TimeoutError(), 'timed out'), (ProbeFailure('HTTP 403 from public route'), 'HTTP 403'),
    (ValueError(), 'expected OAuth JSON')])
def test_public_errors_remain_actionable(row, setup, error, expected):
    """
    GIVEN chat wizard with the supplied error, expected cases.
    WHEN verify() runs.
    THEN not success and expected in checks[-1]['label'] is truthy and the expected
      value is truthy.
    """
    checks, success = verify(row, setup, Mock(side_effect=error))
    assert not success and expected in checks[-1]['label']
    expected_url = ORIGIN + '/.well-known/rokorag-setup/' + setup['attempt']
    assert checks[-1]['url'] == expected_url and expected_url in checks[-1]['label']


@pytest.mark.parametrize('address', ['127.0.0.1', '192.168.1.4', '169.254.169.254', '::1', 'fc00::1'])
def test_probe_rejects_private_dns(address):
    """
    GIVEN chat wizard with the supplied address cases.
    WHEN pytest.raises() runs.
    THEN probe rejects private dns.
    """
    with patch('socket.getaddrinfo', return_value=[(None, None, None, None, (address, 443))]):
        with pytest.raises(ProbeFailure):
            public_addresses('rag.example.com')


@pytest.mark.parametrize('event,args', [
    ('token', {'client': 'other-client', 'token': 'access-a'}),
    ('document', {'document': 'other-doc'}),
    ('register', {'client': 'other-client'})])
def test_unrelated_traffic_cannot_complete_setup(setup, event, args):
    """
    GIVEN chat wizard with the supplied event, args cases.
    WHEN observe() runs.
    THEN unrelated traffic cannot complete setup.
    """
    store = Mock(); store.query.return_value = [setup]
    with patch('shared.chat_setup.SetupStore', return_value=store):
        observe('claude', event, **args)
    assert store.query.call_count == 1


def test_telemetry_hashes_tokens_and_guards_concurrent_attempts(setup):
    """
    GIVEN the chat wizard case configured with store.
    WHEN observe() runs.
    THEN the expected value is truthy and 'revision=(SELECT revision' appears in sql.
    """
    store = Mock(); store.query.return_value = [setup]
    with patch('shared.chat_setup.SetupStore', return_value=store):
        observe('claude', 'token', client='client-a', token='secret-value')
    sql, parameters = store.query.call_args.args
    assert 'attempt=%s' in sql and 'oauth_client IS NOT DISTINCT FROM' in sql
    assert 'revision=(SELECT revision' in sql
    assert 'secret-value' not in str(parameters)
    assert digest('secret-value') in parameters


@pytest.fixture
def ui(row, setup):
    store = Mock()
    store.get.return_value = row
    store.clients.return_value = [row]
    store.get_setup.return_value = setup
    app = FastAPI(); app.include_router(chat_clients.router)
    with patch.object(chat_clients, 'ChatClientStore', return_value=store), \
         patch.object(chat_wizard, 'SetupStore', return_value=store), \
         patch.object(chat_wizard, 'remote_login_status', return_value={'ready': True, 'message': '', 'url': ORIGIN + '/identity'}), \
         patch('console.personal_login.ensure_public_identity'), TestClient(app) as client:
        yield client, store


def test_login_warning_blocks_new_instructions_but_not_verified_connection(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.get() runs.
    THEN login warning blocks new instructions but not verified connection.
    """
    client, store = ui
    setup['events']['token'] = {'at': 'now'}
    with patch.object(chat_wizard, 'remote_login_status', return_value={'ready': False, 'message': 'Configure public sign-in.', 'url': ''}):
        response = client.get(f'/admin/chat-clients/{row["id"]}/edit?step=authorize')
        assert 'Check sign-in' in response.text
        assert 'data-login-ready="false"' in response.text
        assert 'Copy MCP URL' not in response.text
        assert 'press <strong>+ Add</strong> to add a custom connector' not in response.text
        status = client.get(f'/admin/chat-clients/{row["id"]}/wizard/status?step=3').json()
        assert status['login_ready'] is False
        assert status['maximum'] == 4
        assert status['status'] == 'verified'
        assert not status['complete_allowed']


@pytest.mark.parametrize('provider', ['claude', 'openai'])
def test_document_test_and_completion_do_not_check_login_configuration(ui, row, setup, provider):
    """
    GIVEN chat wizard with the supplied provider cases.
    WHEN client.post() runs.
    THEN 'data-step="4"' appears in page.text and the expected value is truthy.
    """
    client, store = ui
    row['provider'] = provider
    setup['events'] = {key: {'at': 'now'} for key in ('token', 'search', 'source', 'document')}
    with patch.object(chat_wizard, 'remote_login_status', side_effect=AssertionError('Unrelated login check')):
        page = client.get(f'/admin/chat-clients/{row["id"]}/edit?step=test')
        assert 'data-step="4"' in page.text
        status = client.get(f'/admin/chat-clients/{row["id"]}/wizard/status?step=4').json()
        assert status['complete_allowed'] and status['document_delivered']
        url = f'/admin/chat-clients/{row["id"]}/wizard/complete'
        stale = client.post(url, data={'confirm': 'on', 'attempt': str(uuid4())})
        assert 'Verification changed' in stale.text
        store.complete.assert_not_called()
        response = client.post(url, data={'confirm': 'on', 'attempt': setup['attempt']}, follow_redirects=False)
        assert response.status_code == 303
        store.complete.assert_called_once_with(row, setup['attempt'])


def test_tracking_existing_activity_does_not_require_login_reconfiguration(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.post() runs.
    THEN tracking existing activity does not require login reconfiguration.
    """
    client, store = ui
    with patch('console.personal_login.ensure_public_identity', side_effect=AssertionError('Unrelated login check')):
        response = client.post(f'/admin/chat-clients/{row["id"]}/wizard/track')
    assert response.json() == {'tracking': True}


def test_full_page_gates_and_preserves_form_during_polling(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.get() runs.
    THEN full page gates and preserves form during polling.
    """
    client, store = ui
    row['state'] = 'failed'
    page = client.get(f'/admin/chat-clients/{row["id"]}/edit?step=test').text
    assert 'data-step="1"' in page and 'name="api_key"' in page
    assert '***************' in page and '<dialog' not in page
    row['state'] = 'connected'
    setup.update(status='pending', phase='address')
    page = client.get(f'/admin/chat-clients/{row["id"]}/edit?step=authorize').text
    assert 'data-step="2"' in page and 'name="origin"' in page
    assert 'name="code"' not in page
    status = client.get(f'/admin/chat-clients/{row["id"]}/wizard/status')
    assert status.headers['cache-control'] == 'no-store'
    assert status.json()['maximum'] == 2
    assert 'name="origin"' not in status.text
    setup.update(status='verified', phase='authorize')
    page = client.get(f'/admin/chat-clients/{row["id"]}/edit').text
    assert 'data-step="3"' in page and 'name="code"' not in page
    assert 'Personal approval authority' in page
    assert 'id="activity-dialog"' in page and 'Existing connector:' in page
    assert 'rows="10"' in page and 'Copy diagnostics' in page
    setup['events'] = {'token': {'message': 'issued'}}
    page = client.get(f'/admin/chat-clients/{row["id"]}/edit').text
    assert 'data-step="4"' in page and 'Confirm and finish setup' in page
    assert 'browser-approval-form' not in page and 'wizard/browser-approve' not in page
    assert '/admin/chat-clients/citations' not in page
    assert page.index('Verification results') < page.index('Confirm and finish setup') < page.index('Technical details')
    assert 'id="document-confirmation"' not in page


def test_wizard_approval_uses_shared_handler_without_marking_delivery(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.post() runs.
    THEN wizard approval uses shared handler without marking delivery.
    """
    from unittest.mock import AsyncMock
    client, store = ui
    setup['events']['token'] = {'at': 'issued'}
    with patch('console.browser_approval.approve', AsyncMock(return_value='Approved')) as approve:
        response = client.post(f'/admin/chat-clients/{row["id"]}/wizard/browser-approve', data={'code': 'A'*32, 'confirm': 'on'})
        assert response.json() == {'approved': True, 'message': 'Approved'}
        approve.assert_awaited_once()
    assert not chat_wizard.evidence(row, setup, 4)['complete_allowed']
    assert not chat_wizard.evidence(row, setup, 4)['document_delivered']


def test_separate_route_step_and_resume(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.get() runs.
    THEN 'data-step="2"' in page and 'Step 2 of 4' in page is truthy and the expected
      value is truthy.
    """
    from html import unescape
    client, store = ui
    store.get_setup.return_value = None
    page = client.get(f'/admin/chat-clients/{row["id"]}/edit').text
    assert 'data-step="2"' in page and 'Step 2 of 4' in page
    assert 'Networking → Tunnels' in page and 'Published application routes' in page
    assert 'Copy Path filter' in page and 'replace your old Path filter' in page
    assert chat_wizard.CLOUDFLARE_PATH_FILTER in unescape(page)
    assert 'Route saved - Next' not in page and 'name="origin"' in page
    page = client.get(f'/admin/chat-clients/{row["id"]}/edit?step=finalize').text
    assert 'data-step="2"' in page and 'name="origin"' in page
    assert 'rokorag.example.com' not in page
    assert 'edit?step=connection' in page
    assert client.get(f'/admin/chat-clients/{row["id"]}/wizard/status').json()['maximum'] == 2


def test_actions_cannot_skip_failed_verification(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.post() runs.
    THEN actions cannot skip failed verification.
    """
    client, store = ui
    setup['status'] = 'failed'
    response = client.post(f'/admin/chat-clients/{row["id"]}/wizard/authorize')
    assert 'Verify the public address' in response.text
    store.begin_authorization.assert_not_called()
    response = client.post(f'/admin/chat-clients/{row["id"]}/wizard/complete', data={'confirm': 'on'})
    assert 'Verify search and document delivery' in response.text
    store.complete.assert_not_called()


def test_address_requires_confirmation_and_deduplicates_pending_checks(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.post() runs.
    THEN address requires confirmation and deduplicates pending checks.
    """
    client, store = ui
    setup.update(phase='address', status='checking')
    client.post(f'/admin/chat-clients/{row["id"]}/wizard/address', data={'origin': ORIGIN})
    store.begin.assert_not_called()
    response = client.post(f'/admin/chat-clients/{row["id"]}/wizard/address', data={'origin': 'https://new.example.com'})
    assert 'Confirm the address change' in response.text
    assert 'value="https://new.example.com"' in response.text
    store.finalize.assert_not_called()
    setup['status'] = 'failed'
    client.post(f'/admin/chat-clients/{row["id"]}/wizard/address', data={'origin': ORIGIN})
    store.begin.assert_called_once_with(row, 'address')


def test_saved_address_retry_and_failed_save_preserve_confirmation(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.post() runs.
    THEN 'Verify Public Address</button>' appears in response.text and re.search() is
      truthy.
    """
    client, store = ui
    setup.update(status='failed', phase='address')
    response = client.post(f'/admin/chat-clients/{row["id"]}/wizard/address', data={'origin': ORIGIN})
    assert 'Verify Public Address</button>' in response.text
    assert re.search(r'name="confirm"\s+checked', response.text)
    store.finalize.assert_not_called()
    from shared.model_sources import ModelSourceError
    store.finalize.side_effect = ModelSourceError('Could not save')
    response = client.post(f'/admin/chat-clients/{row["id"]}/wizard/address',
                          data={'origin': 'https://changed.example.com', 'confirm': 'on'})
    assert 'value="https://changed.example.com"' in response.text
    assert re.search(r'name="confirm"\s+checked', response.text)
    assert 'Save and verify public address</button>' in response.text


def test_step_scoped_checks_and_resume(ui, row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN client.get() runs.
    THEN tunnel['status'] equals 'verified' and 'HTTP 500' is absent from json.dumps().
    """
    client, store = ui
    setup.update(status='failed', phase='address', checks=[{'label': 'HTTPS HTTP 500', 'ok': False}])
    tunnel = client.get(f'/admin/chat-clients/{row["id"]}/wizard/status?step=1').json()
    assert tunnel['status'] == 'verified'
    assert 'HTTP 500' not in json.dumps(tunnel)
    route = client.get(f'/admin/chat-clients/{row["id"]}/wizard/status?step=2').json()
    assert route['previous_attempt'] and 'HTTP 500' in json.dumps(route)
    assert 'Authenticated Cloudflare' not in json.dumps(route)
    page = client.get(f'/admin/chat-clients/{row["id"]}/edit?step=manage').text
    assert 'data-step="1"' in page
    assert 'Revoke Claude access' in page
    assert 'aria-current="step"' in page


def test_challenge_relay_uses_backend_without_mcp_database_settings(setup):
    """
    GIVEN the chat wizard case configured with backend and store.
    WHEN asyncio.run() runs.
    THEN challenge relay uses backend without MCP database settings.
    """
    from mcp_service.setup_challenge import forward_challenge
    from app.api.routes.chat_oauth import router
    backend = FastAPI(); backend.include_router(router)
    store = Mock(); store.query.return_value = [{'challenge': setup['challenge']}]
    request = Request({'type': 'http', 'headers': [], 'path_params': {'attempt': setup['attempt']}})
    with patch.dict(os.environ, {}, clear=True), patch('shared.chat_setup.SetupStore', return_value=store):
        response = asyncio.run(forward_challenge(SimpleNamespace(provider='claude', backend_url='http://backend'),
                               request, httpx.ASGITransport(app=backend)))
    assert response.status_code == 200
    assert json.loads(response.body) == {'challenge': setup['challenge']}
    sql, args = store.query.call_args.args
    assert 's.revision=c.revision' in sql and "interval '10 minutes'" in sql
    assert args == ('claude', setup['attempt'])


@pytest.mark.parametrize('failure,status', [('missing', 404), ('database', 503), ('network', 503)])
def test_challenge_backend_errors_are_not_unhandled_500s(setup, failure, status):
    """
    GIVEN chat wizard with the supplied failure, status cases.
    WHEN asyncio.run() runs.
    THEN challenge backend errors are not unhandled 500s.
    """
    from mcp_service.setup_challenge import forward_challenge
    from app.api.routes.chat_oauth import router
    from shared.model_sources import ModelSourceError
    backend = FastAPI(); backend.include_router(router)
    store = Mock(); store.query.return_value = []
    if failure == 'database':
        store.query.side_effect = ModelSourceError('database unavailable')
    request = Request({'type': 'http', 'headers': [], 'path_params': {'attempt': setup['attempt']}})
    transport = httpx.ASGITransport(app=backend)
    if failure == 'network':
        def fail(request):
            raise httpx.ConnectError('backend offline')
        transport = httpx.MockTransport(fail)
    with patch.dict(os.environ, {}, clear=True), patch('shared.chat_setup.SetupStore', return_value=store):
        response = asyncio.run(forward_challenge(SimpleNamespace(provider='claude', backend_url='http://backend'), request, transport))
    assert response.status_code == status
    assert response.headers['cache-control'] == 'no-store'
    if status == 503:
        assert response.headers['x-rokorag-setup-error'] == 'backend_unavailable'
        assert json.loads(response.body)['request_id']


def test_native_authorize_and_token_responses_are_observed_in_backend():
    """
    GIVEN the chat wizard case configured with backend.
    WHEN the client sends POST /api/v1/chat/claude/oauth/authorize.
    THEN native authorize and token responses are observed in backend.
    """
    from app.api.routes.chat_oauth import router
    backend = FastAPI(); backend.include_router(router)
    with TestClient(backend) as client, patch.dict(os.environ, {'ROKORAG_CLAUDE_ORIGIN': ORIGIN}, clear=True), \
         patch('app.services.native_storage_service.NativeStorageService._exchange') as native, \
         patch('shared.chat_setup.observe') as record:
        native.return_value = {'status': 200, 'text': 'approve', 'contentType': 'text/plain'}
        response = client.post('/api/v1/chat/claude/oauth/authorize', content='client_id=client-a')
        assert response.status_code == 200
        record.assert_called_with('claude', 'authorize', client='client-a')
        native.return_value = {'status': 200, 'body': {'access_token': 'issued-token'}}
        response = client.post('/api/v1/chat/claude/oauth/token', content='client_id=client-a&grant_type=authorization_code')
        assert response.status_code == 200
        record.assert_called_with('claude', 'token', client='client-a', token='issued-token')


def test_backend_records_search_and_source_only_after_success():
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN api_search.search() runs.
    THEN backend records search and source only after success.
    """
    from app.api.routes import search as api_search, documents
    from app.schemas.search import SearchRequest
    from shared.source_documents import SourceDocumentInput
    from fastapi import HTTPException
    with patch('shared.chat_setup.observation_attempts', return_value=['attempt']), patch('shared.chat_setup.observe') as record, patch.object(api_search, '_search', return_value={}) as search:
        api_search.search(SearchRequest(query='fixture'), 'Bearer issued-token', 'claude')
        record.assert_called_once_with('claude', 'search', token='issued-token', documents=[], attempts=['attempt'], local_client='claude')
        record.reset_mock(); search.side_effect = HTTPException(401)
        with pytest.raises(HTTPException):
            api_search.search(SearchRequest(query='fixture'), 'Bearer issued-token', 'claude')
        record.assert_not_called()
    identifier = uuid4()
    with patch('shared.chat_setup.observation_attempts', return_value=['attempt']), patch('shared.chat_setup.observe') as record, \
         patch.object(documents, 'native_identity', return_value=(Mock(), 'issued-token')), \
         patch.object(documents, 'SourceDocuments') as source:
        source.return_value.lookup.return_value = Mock()
        documents.get_source_document(SourceDocumentInput(document_id=identifier), 'Bearer issued-token', 'claude')
        record.assert_called_once_with('claude', 'source', token='issued-token', document=str(identifier), attempts=['attempt'], local_client='claude')


@pytest.mark.parametrize('fail', [False, True])
def test_backend_document_delivery_requires_successful_stream_completion(fail):
    """
    GIVEN chat wizard with the supplied fail cases.
    WHEN pytest.raises() runs.
    THEN backend document delivery requires successful stream completion.
    """
    from app.api.routes import source_browser
    metadata = SimpleNamespace(length=3, size=3, offset=0, etag='fixture', partial=False)
    def chunks():
        yield b'abc'
        if fail:
            raise RuntimeError('interrupted')
    async def consume(response):
        async for _ in response.body_iterator:
            pass
    identifier = uuid4()
    with patch.object(source_browser, 'configuration'), patch.object(source_browser, 'SourceDocuments') as source, \
         patch('shared.chat_setup.observation_attempts', return_value=['attempt']), patch('shared.chat_setup.observe') as record:
        source.return_value.open.return_value = ('file.txt', metadata, chunks(), Mock())
        response = source_browser.access_document(identifier, 'session')
        if fail:
            with pytest.raises(RuntimeError):
                asyncio.run(consume(response))
            record.assert_not_called()
        else:
            asyncio.run(consume(response))
            record.assert_called_once_with('claude', 'document', document=str(identifier), attempts=['attempt'])


@pytest.mark.parametrize('listing', [True, False])
def test_local_desktop_document_lookup_is_search_evidence(listing):
    """GIVEN a direct Claude setup attempt, WHEN list or get returns a citation, THEN its lookup and document belong to that attempt."""
    from app.api.routes import documents
    identifier = uuid4()
    citation = SimpleNamespace(document_id=identifier, source_url=f'{ORIGIN}/d/{identifier}')
    payload = SimpleNamespace(results=[citation]) if listing else citation
    route = documents.list_documents if listing else documents.get_document
    service = 'DocumentListingService' if listing else 'DocumentRetrievalService'
    with patch.object(documents, 'native_identity', return_value=(Mock(), 'access-a')), \
         patch.object(documents, 'add_citations', return_value=payload), patch.object(documents, service), \
         patch('shared.chat_setup.observation_attempts', return_value=['attempt']) as attempts, \
         patch('shared.chat_setup.observe') as record:
        assert route(Mock(), 'Bearer access-a', 'direct', '', 'claude') is payload
    attempts.assert_called_once_with('direct', 'claude')
    record.assert_called_once_with('direct', 'search', token='access-a', documents=[str(identifier)],
                                   attempts=['attempt'], local_client='claude')


@pytest.mark.parametrize('listing', [True, False])
def test_document_tool_citation_preserves_delivery_when_search_happens_later(row, setup, listing):
    """GIVEN an authenticated tool citation, WHEN its original opens before search, THEN both checks pass once search arrives."""
    from app.api.routes import documents
    identifier = uuid4()
    citation = SimpleNamespace(document_id=identifier, source_url=f'{ORIGIN}/d/{identifier}')
    payload = SimpleNamespace(results=[citation, SimpleNamespace(document_id=uuid4(), source_url=None)]) if listing else citation
    route = documents.list_documents if listing else documents.get_document
    store = 'DocumentListingService' if listing else 'DocumentRetrievalService'
    method = 'list_authorized' if listing else 'get_authorized'
    setup['events'] = {'token': {'at': 'issued'}}

    def record(provider, event, *, token, documents, attempts):
        """Apply observations only for the test's active Claude attempt."""
        if provider == 'claude' and attempts == [setup['attempt']]:
            setup['events'].update(request_evidence(setup, event, token, None, documents) or {})

    with patch.object(documents, 'native_identity', return_value=(Mock(), 'access-a')), \
         patch.object(documents, 'add_citations', return_value=payload), \
         patch.object(documents, store) as service, \
         patch('shared.chat_setup.observation_attempts', return_value=[setup['attempt']]), \
         patch('shared.chat_setup.observe', side_effect=record):
        getattr(service.return_value, method).return_value = payload
        assert route(Mock(), 'Bearer access-a', 'claude', '') is payload
    assert setup['events']['_documents'] == [digest(str(identifier))]
    assert request_evidence(setup, 'document', None, str(uuid4()), []) is None
    setup['events'].update(request_evidence(setup, 'document', None, str(identifier), []))
    assert chat_wizard.evidence(row, setup, 4)['document_delivered']
    assert not chat_wizard.evidence(row, setup, 4)['complete_allowed']
    setup['events'].update(request_evidence(setup, 'search', 'access-a', None, []))
    assert chat_wizard.evidence(row, setup, 4)['complete_allowed']


def test_worker_does_not_run_duplicate_checks(row, setup):
    """
    GIVEN the chat wizard case configured with manager and pending.
    WHEN manager.check_setup() runs.
    THEN worker does not run duplicate checks.
    """
    from mcp_service.manager import Manager
    manager = Manager(store=Mock(), credentials=Mock())
    manager.probes.shutdown()
    manager.probes = Mock()
    pending = Future(); manager.probe_job = pending
    with patch('shared.chat_setup.SetupStore') as factory:
        manager.check_setup([row]); factory.assert_not_called()
        pending.set_result(None)
        setup.update(phase='address', status='pending')
        factory.return_value.get_setup.return_value = setup
        factory.return_value.query.return_value = [setup]
        manager.check_setup([row])
        manager.probes.submit.assert_called_once()


def test_cloudflare_auth_rejection_is_distinct_from_ingress_errors():
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN output.cloudflare_authentication_failure() runs.
    THEN cloudflare auth rejection is distinct from ingress errors.
    """
    from mcp_service.tunnel_diagnostics import TunnelDiagnostics
    output = TunnelDiagnostics()
    output.add('Origin returned 401 Unauthorized')
    assert not output.cloudflare_authentication_failure()
    output.add('Register tunnel error: Invalid tunnel secret')
    assert output.cloudflare_authentication_failure()
    output.add('Registered tunnel connection connIndex=0')
    assert not output.cloudflare_authentication_failure()


@pytest.mark.postgres
@pytest.mark.skipif(not os.environ.get('PIPELINE_TEST_DATABASE_URL'), reason='isolated PostgreSQL required')
def test_persisted_attempts_ignore_stale_results_and_unrelated_traffic(row):
    """
    GIVEN the chat wizard case configured with URL.
    WHEN conninfo_to_dict(url)['dbname'].startswith() runs.
    THEN conninfo_to_dict(url)['dbname'].startswith() is truthy and
      store.get_setup(row)['status'] equals 'pending'.
    """
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    url = os.environ['PIPELINE_TEST_DATABASE_URL']
    assert conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_')
    with psycopg.connect(url) as connection:
        connection.execute('DROP SCHEMA IF EXISTS ai CASCADE; CREATE SCHEMA ai')
        for name in ('004_credential_cache_epochs.sql', '007_chat_clients.sql', '010_claude_chat_clients.sql',
                     '011_chat_client_singletons.sql', '012_claude_tunnel_setup.sql', '018_chat_setup.sql'):
            connection.execute((Path('deployment/sql/migrations/ai') / name).read_text().split('-- migrate:down')[0])
    store = SetupStore(url)
    store.save_client(row)
    row = store.get(row['id'])
    first = store.begin(row, 'address')
    second = store.begin(row, 'address')
    store.finish_probe(first, [{'label': 'stale', 'ok': True}], True)
    assert store.get_setup(row)['status'] == 'pending'
    store.finish_probe(second, [{'label': 'HTTPS verified', 'ok': True}], True)
    store.begin_authorization(row)
    current_attempt = store.get_setup(row)['attempt']
    with patch('shared.chat_setup.SetupStore', return_value=store):
        observe('claude', 'register', client='client-a')
        observe('claude', 'token', client='client-b', token='wrong-token')
        assert 'token' not in store.get_setup(row)['events']
        observe('claude', 'token', client='client-a', token='good-token')
        observe('claude', 'search', token='wrong-token')
        assert 'search' not in store.get_setup(row)['events']
        observe('claude', 'source', token='good-token', documents=['doc-a'])
        observe('claude', 'document', document='doc-b')
        assert not store.complete(row, current_attempt)
        observe('claude', 'document', document='doc-a')
        assert 'document' in store.get_setup(row)['events']
        assert not store.complete(row, current_attempt)
        observe('claude', 'search', token='good-token')
    assert not store.complete(row, first['attempt'])
    assert store.complete(row, current_attempt)
    assert store.get(row['id'])['setup_status'] == 'complete'

    # Repair an existing connector without issuing a new OAuth token.
    store.begin_authorization(row)
    active = store.get_setup(row)
    store.begin_authorization(row, resume=True)
    assert store.get_setup(row)['attempt'] == active['attempt']
    store.record_activity(active['attempt'], 'existing-token', 'tools/list')
    candidate = store.get_setup(row)['events']['activity']
    assert 'existing-token' not in json.dumps(candidate)
    assert candidate['token_hash'] == digest('existing-token')
    assert not store.complete(row, active['attempt'])
    store.record_activity(active['attempt'], 'other-token', 'tools/call')
    assert store.get_setup(row)['events']['activity']['id'] == candidate['id']
    assert store.decide_activity(row, active['attempt'], candidate['id'], False)
    assert not store.decide_activity(row, active['attempt'], candidate['id'], True)
    store.record_activity(active['attempt'], 'existing-token', 'tools/list')
    candidate = store.get_setup(row)['events']['activity']
    assert store.decide_activity(row, active['attempt'], candidate['id'], True)
    with patch('shared.chat_setup.SetupStore', return_value=store):
        observe('claude', 'search', token='existing-token')
        observe('claude', 'source', token='existing-token', document='doc-b')
        observe('claude', 'document', document='doc-b')
        before = store.get_setup(row)
        # Duplicate confirmation must not erase downstream evidence.
        assert store.decide_activity(row, active['attempt'], candidate['id'], True)
        assert store.get_setup(row)['events'] == before['events']
        # An unrelated authorization must not take over the confirmed connector.
        observe('claude', 'authorize', client='other-client')
        observe('claude', 'token', client='other-client', token='other-token')
        assert store.get_setup(row)['token_hash'] == digest('existing-token')
    assert store.complete(row, active['attempt'])
    store.begin_authorization(row)
    assert not store.record_activity(active['attempt'], 'existing-token', 'tools/list')
    assert not store.decide_activity(row, active['attempt'], candidate['id'], True)
    # A search that triggers the activity dialog remains evidence after confirmation.
    from shared.chat_setup import observation_attempts
    with patch('shared.chat_setup.SetupStore', return_value=store):
        snapshot = observation_attempts('claude')
        observe('claude', 'search', token='repair-token', documents=['result-a', 'result-b'], attempts=snapshot)
        pending = store.get_setup(row)
        assert 'search' not in pending['events']
        candidate = pending['events']['activity']
        assert 'search' in candidate['evidence']
        assert digest('result-a') in candidate['documents']
        assert not store.complete(row, pending['attempt'])
        assert store.decide_activity(row, pending['attempt'], candidate['id'], True)
        promoted = store.get_setup(row)
        assert 'search' in promoted['events'] and 'source' in promoted['events']
        assert 'token_hash' not in promoted['events']['activity_confirmed']
        observe('claude', 'document', document='unrelated', attempts=snapshot)
        assert not store.complete(row, pending['attempt'])
        observe('claude', 'document', document='result-b', attempts=snapshot)
        assert store.complete(row, pending['attempt'])
        store.begin_authorization(row)
        observe('claude', 'search', token='repair-token', documents=['result-a'], attempts=snapshot)
        assert not store.get_setup(row)['events']
    old = store.get_setup(row)
    store.save_client(dict(row, name='Changed connection'))
    current = store.get(row['id'])
    assert store.get_setup(current) is None
    store.finish_probe(old, [], True)
    assert store.get(current['id'])['setup_status'] is None


def test_document_delivery_guidance_uses_browser_login(row, setup):
    """
    GIVEN the chat wizard fixtures used by this case.
    WHEN chat_wizard.evidence() runs.
    THEN document delivery guidance uses browser login.
    """
    setup.update(status='verified', events={'token': {'at': 'now'}, 'search': {'at': 'now'}, 'source': {'at': 'now'}})
    instruction = chat_wizard.evidence(row, setup, 4)['next_action']
    assert 'Sign in to RokoRAG' in instruction
    assert 'paste' not in instruction
