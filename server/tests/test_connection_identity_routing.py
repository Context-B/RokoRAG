"""Check Console and proxy identity routing with test requests and simulated realm state.

Run the test functions with pytest. They exercise URL generation and realm
reconciliation without contacting the identity provider.
"""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from starlette.requests import Request

from shared.identity_routing import proxy_headers, require_connection_host
from console import personal_login
from mcp_service.public_login import check_response, check_discovery


@pytest.mark.parametrize('origin', ['https://192.168.13.8', 'https://claude.example.test', 'https://chatgpt.example.test'])
def test_login_service_uses_connection_origin_not_console_setting(origin, monkeypatch):
    """
    GIVEN connection identity routing with the supplied origin cases.
    WHEN personal_login.authorization_service() runs.
    THEN login service uses connection origin not console setting.
    """
    monkeypatch.setenv('KEYCLOAK_PUBLIC_URL', 'https://wrong.example.test/identity')
    monkeypatch.setenv('CONSOLE_OIDC_CLIENT_SECRET', 'test-secret')
    monkeypatch.setenv('DATABASE_URL', 'unused')
    monkeypatch.setenv('MCP_IDENTITY_MODE', 'native_single_user')
    provider = 'direct' if '192.' in origin else 'claude' if 'claude' in origin else 'openai'
    bootstrap = Mock()
    bootstrap.get_state.return_value = SimpleNamespace(setup_required=False, identity_mode='local')
    # Console must never reach Keycloak administration for Personal sign-in; the
    # deployment host provisions these clients.
    with patch.object(personal_login.IdentityBootstrapService, 'from_environment', return_value=bootstrap), \
         patch.object(personal_login, 'verify_public_issuer') as verify, \
         patch.object(personal_login, 'provisioned_personal_client',
                      return_value='rokorag-personal-' + provider) as provisioned:
        service = personal_login.authorization_service(provider, origin)
    assert not [name for name in bootstrap.keycloak.mock_calls]
    provisioned.assert_called_once_with(provider, origin)
    assert service.oidc.issuer == origin + '/identity/realms/rokorag'
    assert service.oidc.callback_uri == origin + '/personal/callback'
    assert service.oidc.repository.binding == ('rokorag-personal-' + provider,
                                              service.oidc.issuer, service.oidc.callback_uri)
    if provider == 'direct':
        verify.assert_not_called()
    else:
        verify.assert_called_once_with(origin + '/identity')


def test_changed_connection_origin_cannot_complete_another_callback():
    """
    GIVEN the connection identity routing fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN changed connection origin cannot complete another callback.
    """
    with patch.object(personal_login, 'origin_for', return_value='https://local.example.test'), \
         patch.object(personal_login, 'authorization_service') as service:
        with pytest.raises(personal_login.PersonalRoutingError):
            personal_login.dispatch('direct', 'callback', personal_login.LoginRequest(
                origin='https://remote.example.test', cookie='cookie', code='code', state='state'))
        service.assert_not_called()


@pytest.mark.parametrize('headers', [
    [('host', 'evil.example.test')],
    [('host', 'chat.example.test'), ('x-forwarded-host', 'evil.example.test')],
    [('host', 'chat.example.test'), ('host', 'evil.example.test')],
    [('host', 'chat.example.test'), ('x-forwarded-proto', 'http')],
    [('host', 'chat.example.test'), ('forwarded', 'host=evil.example.test')],
])
def test_untrusted_hosts_cannot_choose_issuer(headers):
    """
    GIVEN connection identity routing with the supplied headers cases.
    WHEN pytest.raises() runs.
    THEN untrusted hosts cannot choose issuer.
    """
    request = Request({'type': 'http', 'headers': [(k.encode(), v.encode()) for k, v in headers]})
    with pytest.raises(ValueError):
        require_connection_host(request, 'https://chat.example.test')


def test_validated_origin_builds_all_keycloak_forwarding_headers():
    """
    GIVEN the connection identity routing fixtures used by this case.
    WHEN proxy_headers() runs.
    THEN headers equals the expected value.
    """
    headers = proxy_headers('https://server.example.test/identity')
    assert headers == {'Host': 'server.example.test', 'X-Forwarded-Host': 'server.example.test',
                       'X-Forwarded-Proto': 'https', 'X-Forwarded-Port': '443',
                       'X-Forwarded-Prefix': '/identity'}


def test_other_public_connection_is_not_an_acceptable_login_redirect():
    """
    GIVEN the connection identity routing fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN other public connection is not an acceptable login redirect.
    """
    with pytest.raises(ValueError):
        check_response({'location': 'https://other.example.test/personal/callback'}, b'', 'https://chat.example.test')
    with pytest.raises(ValueError):
        check_response({'content-type': 'text/html'}, b'<form action="https://other.example.test/login">', 'https://chat.example.test')
    with pytest.raises(ValueError):
        check_discovery({'issuer': 'https://other.example.test/identity/realms/rokorag'},
                        'https://chat.example.test/identity/realms/rokorag')


def test_keycloak_reconciliation_retires_pairing_theme_and_removes_fixed_frontend_attribute():
    """
    GIVEN an existing realm with a fixed frontend URL and another saved attribute.
    WHEN provisioning reconciles the realm.
    THEN the stock pairing page is restored and the unrelated attribute is preserved.
    """
    from console.services.identity_bootstrap_service import KeycloakAdminClient
    client = KeycloakAdminClient('http://keycloak:8080', 'admin', 'secret')
    with patch.object(client, '_request', side_effect=[
        (200, {'loginTheme': 'rokorag', 'attributes': {'frontendUrl': 'https://old.example.test/identity', 'other': 'retained'}}),
        (204, None)]) as request, patch.object(client, '_ensure_console_client'), patch.object(client, 'configure_audit_history'), \
            patch.object(client, 'configure_identity_administration'):
        client.provision_base_realm('https://server.example.test', 'client-secret')
    assert request.call_args.args[2] == {'loginTheme': '', 'attributes': {'other': 'retained'}}


def test_local_proxy_overwrites_browser_headers_and_preserves_prefix():
    """
    GIVEN the connection identity routing case configured with profile.
    WHEN dynamic() runs.
    THEN local proxy overwrites browser headers and preserves prefix.
    """
    import json
    from scripts.deployment.ingress_render import dynamic
    profile = {'version': 1, 'hostname': '192.168.13.8', 'mode': 'generated', 'revision': 'a' * 32}
    headers = json.loads(dynamic(profile))['http']['middlewares']['identity-origin']['headers']['customRequestHeaders']
    assert headers['X-Forwarded-Host'] == '192.168.13.8'
    assert headers['X-Forwarded-Proto'] == 'https'
    assert headers['X-Forwarded-Prefix'] == '/identity'
    assert headers['Forwarded'] == ''
