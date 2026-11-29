"""Exercise the public login broker and Windows host provisioning readiness.

Pytest calls the tests with simulated discovery, Keycloak and database results;
no network or database writes leave the test process.
"""
import io
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from console import personal_login as login
from scripts.deployment import windows_personal_signin as reconcile

PUBLIC = 'https://chat.example.test/identity'
ISSUER = PUBLIC + '/realms/rokorag'


@pytest.mark.parametrize('recorded', [None, 'https://old.example.test', 'https://chat.example.test'])
def test_wizard_requires_a_client_provisioned_for_this_address(recorded):
    """GIVEN valid discovery, WHEN the wizard checks sign-in, THEN only the matching recorded origin is ready."""
    state = SimpleNamespace(setup_required=False, identity_mode='local')
    service = SimpleNamespace(get_state=lambda: state)
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = (recorded,) if recorded else None
    with patch.dict(login.os.environ, {'DATABASE_URL': 'test', 'MCP_IDENTITY_MODE': 'native_single_user'}), \
         patch.object(login.IdentityBootstrapService, 'from_environment', return_value=service), \
         patch.object(login, 'origin_for', return_value=PUBLIC.removesuffix('/identity')), \
         patch.object(login.psycopg, 'connect', return_value=nullcontext(connection)), \
         patch.object(login, 'verify_public_issuer'):
        status = login.remote_login_status('claude')
    ready = recorded == 'https://chat.example.test'
    assert status['ready'] is ready
    assert status['url'] == (PUBLIC if ready else '')
    assert ready or 'Waiting for the deployment host' in status['message']


class ProvisioningRecord:
    """Model the persisted Claude origin so tests can observe inserts and deletes."""

    def __init__(self, origin):
        """Start with the saved origin or None for an unprovisioned client."""
        self.origin = origin

    def execute(self, statement, parameters=()):
        """Apply the reconciliation SQL operations to this in-memory record."""
        if statement.startswith('SELECT origin'):
            return SimpleNamespace(fetchone=lambda: (self.origin,) if self.origin else None)
        if statement.startswith('DELETE'):
            self.origin = None
        if statement.startswith('INSERT'):
            _, _, self.origin = parameters


@pytest.mark.parametrize('recorded', [None, 'https://old.example.test', 'https://chat.example.test'])
def test_windows_reconciles_only_missing_or_changed_sign_in(recorded):
    """GIVEN a Native-acknowledged address, WHEN Windows reconciles, THEN it records the current address without rewriting a matching client."""
    origin = 'https://chat.example.test'
    connection = ProvisioningRecord(recorded)
    admin = Mock()
    admin.provision_personal_client.return_value = 'rokorag-personal-claude'
    service = SimpleNamespace(keycloak=admin, console_client_secret='test')
    with patch.object(reconcile, '_desired_origin', return_value=origin):
        assert reconcile.reconcile(connection, service) == 'ready'
    assert connection.origin == origin
    assert admin.provision_personal_client.call_count == (0 if recorded == origin else 1)


def test_windows_retries_after_a_failed_keycloak_update():
    """GIVEN a different saved address, WHEN Keycloak fails and a later pass succeeds, THEN readiness reflects only the successful write."""
    origin = 'https://chat.example.test'
    connection = ProvisioningRecord('https://old.example.test')
    admin = Mock()
    admin.provision_personal_client.side_effect = [RuntimeError('temporarily unavailable'), 'rokorag-personal-claude']
    service = SimpleNamespace(keycloak=admin, console_client_secret='test')
    with patch.object(reconcile, '_desired_origin', return_value=origin):
        with pytest.raises(RuntimeError):
            reconcile.reconcile(connection, service)
        assert connection.origin is None
        assert reconcile.reconcile(connection, service) == 'ready'
    assert connection.origin == origin


def test_windows_provisions_direct_sign_in_on_the_published_port(monkeypatch):
    """GIVEN acknowledged direct access on port 9443, WHEN Windows reconciles, THEN the local client gets that exact callback origin."""
    origin = 'https://bigboy:9443'
    monkeypatch.setenv('ROKORAG_DIRECT_ORIGIN', origin)
    connection = ProvisioningRecord(None)
    service = SimpleNamespace(keycloak=Mock(), console_client_secret='test')
    with patch('shared.direct_mcp.DirectMcpStore') as store:
        store.return_value.get.return_value = {'enabled': True, 'ready': False}
        assert reconcile.reconcile(connection, service, 'direct') == 'waiting'
        store.return_value.get.return_value['ready'] = True
        assert reconcile.reconcile(connection, service, 'direct') == 'ready'
    service.keycloak.provision_personal_client.assert_called_once_with('direct', origin, 'test')
    assert connection.origin == origin


def test_windows_waits_for_native_and_discards_evidence_if_address_changes_during_provisioning():
    """GIVEN an unacknowledged or changing address, WHEN Windows reconciles, THEN neither pass records the obsolete callback."""
    connection = ProvisioningRecord(None)
    admin = Mock()
    admin.provision_personal_client.return_value = 'rokorag-personal-claude'
    service = SimpleNamespace(keycloak=admin, console_client_secret='test')
    with patch.object(reconcile, '_desired_origin', side_effect=[None, 'https://old.example.test', 'https://new.example.test']):
        assert reconcile.reconcile(connection, service) == 'waiting'
        assert admin.provision_personal_client.call_count == 0
        assert reconcile.reconcile(connection, service) == 'waiting'
    assert connection.origin is None


@pytest.mark.parametrize('public', ['https://192.168.13.8/identity', 'https://localhost/identity', 'https://chat.example.test'])
def test_remote_login_cannot_redirect_to_internal_or_malformed_issuer(public):
    """
    GIVEN personal login routing with the supplied public cases.
    WHEN pytest.raises() runs.
    THEN remote login cannot redirect to internal or malformed issuer.
    """
    with patch.object(login, 'urlopen') as fetch:
        with pytest.raises(login.PersonalRoutingError):
            login.verify_public_issuer(public)
        fetch.assert_not_called()


@pytest.mark.parametrize('issuer,endpoint,ok', [
    (ISSUER, ISSUER + '/protocol/openid-connect/auth', True),
    ('https://192.168.13.8/identity/realms/rokorag', ISSUER + '/protocol/openid-connect/auth', False),
    (ISSUER, 'https://other.example.test/identity/realms/rokorag/protocol/openid-connect/auth', False),
])
def test_runtime_keycloak_must_advertise_this_connection_issuer(issuer, endpoint, ok):
    """
    GIVEN personal login routing with the supplied issuer, endpoint, ok cases.
    WHEN pytest.raises() runs.
    THEN runtime Keycloak must advertise this connection issuer.
    """
    with patch.object(login, 'urlopen', return_value=io.BytesIO(json.dumps({'issuer': issuer, 'authorization_endpoint': endpoint}).encode())) as fetch:
        if ok:
            login.verify_public_issuer(PUBLIC)
        else:
            with pytest.raises(login.PersonalRoutingError):
                login.verify_public_issuer(PUBLIC)
        headers = dict(fetch.call_args.args[0].header_items())
        assert headers['X-forwarded-host'] == 'chat.example.test'
        assert headers['X-forwarded-prefix'] == '/identity'


def test_readiness_check_never_switches_deployment_identity():
    """
    GIVEN the personal login routing fixtures used by this case.
    WHEN login.ensure_public_identity() runs.
    THEN status receives the expected call and call receives no calls.
    """
    with patch.object(login, 'origin_for', return_value='https://chatgpt.example.test'), \
         patch.object(login, 'remote_login_status', return_value={'ready': True}) as status, \
         patch('shared.ingress_client.call') as call:
        login.ensure_public_identity('https://chatgpt.example.test', 'openai')
        status.assert_called_once_with('openai')
        call.assert_not_called()


def test_unconfigured_remote_login_returns_actionable_error_instead_of_internal_redirect():
    """
    GIVEN the personal login routing case configured with app.
    WHEN the client sends POST /personal/claude/authorize.
    THEN unconfigured remote login returns actionable error instead of internal
      redirect.
    """
    app = FastAPI()
    app.include_router(login.router)
    with patch.object(login, 'dispatch', side_effect=login.PersonalRoutingError('Internal issuer')):
        response = TestClient(app).post('/personal/claude/authorize', json={'query': 'client_id=test'})
    assert response.status_code == 503
    assert 'Sign-in is unavailable' in response.text
    assert 'Cloudflare tunnel' in response.text
    assert 'location' not in response.headers
