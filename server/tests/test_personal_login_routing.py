import io
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from console import personal_login as login

PUBLIC = 'https://chat.example.test/identity'
ISSUER = PUBLIC + '/realms/rokorag'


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
