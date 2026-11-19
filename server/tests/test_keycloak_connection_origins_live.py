"""Opt-in check against an isolated Keycloak, never an installed realm.

Set ROKORAG_TEST_KEYCLOAK_URL to its loopback HTTP port. The instance must
have test-admin / isolated-test-only bootstrap credentials and no real data.
Requests emulate the trusted proxy after HTTPS termination.
"""
import base64
import hashlib
import os
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest


class LoginForm(HTMLParser):
    action = ''

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form' and attrs.get('id') == 'kc-form-login':
            self.action = attrs['action']


def test_keycloak_preserves_two_origins_through_login_and_exchange():
    """
    GIVEN the Keycloak connection origins live case configured with base and realm.
    WHEN client.delete() runs.
    THEN Keycloak preserves two origins through login and exchange.
    """
    base = os.environ.get('ROKORAG_TEST_KEYCLOAK_URL')
    if not base:
        pytest.skip('Requires an isolated Keycloak test instance')
    assert urlsplit(base).hostname in {'localhost', '127.0.0.1'}
    realm = 'origin-test-' + uuid4().hex
    with httpx.Client(timeout=30, follow_redirects=False) as client:
        token = client.post(base + '/realms/master/protocol/openid-connect/token', data={
            'grant_type': 'password', 'client_id': 'admin-cli',
            'username': 'test-admin', 'password': 'isolated-test-only'})
        token.raise_for_status()
        admin = {'Authorization': 'Bearer ' + token.json()['access_token']}
        response = client.post(base + '/admin/realms', headers=admin, json={
            'realm': realm, 'enabled': True, 'sslRequired': 'none',
            'users': [{'username': 'owner', 'enabled': True, 'emailVerified': True,
                       'firstName': 'Test', 'lastName': 'Owner', 'email': 'owner@example.test',
                       'credentials': [{'type': 'password', 'value': 'isolated-test-only'}]}],
            'clients': [{'clientId': 'local', 'publicClient': True, 'standardFlowEnabled': True,
                         'redirectUris': ['https://server.example.test/personal/callback']},
                        {'clientId': 'remote', 'publicClient': True, 'standardFlowEnabled': True,
                         'redirectUris': ['https://tunnel.example.test/personal/callback']}]})
        response.raise_for_status()
        try:
            for name, host in [('local', 'server.example.test'), ('remote', 'tunnel.example.test')]:
                headers = {'X-Forwarded-Host': host, 'X-Forwarded-Proto': 'https',
                           'X-Forwarded-Port': '443', 'X-Forwarded-Prefix': '/identity'}
                issuer = f'https://{host}/identity/realms/{realm}'
                discovery = client.get(base + f'/realms/{realm}/.well-known/openid-configuration', headers=headers)
                discovery.raise_for_status()
                assert discovery.json()['issuer'] == issuer
                assert discovery.json()['authorization_endpoint'] == issuer + '/protocol/openid-connect/auth'
                verifier = 'v' * 64
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
                page = client.get(base + f'/realms/{realm}/protocol/openid-connect/auth', headers=headers, params={
                    'client_id': name, 'redirect_uri': f'https://{host}/personal/callback',
                    'response_type': 'code', 'scope': 'openid', 'state': name, 'nonce': name,
                    'prompt': 'login', 'code_challenge': challenge, 'code_challenge_method': 'S256'})
                page.raise_for_status()
                form = LoginForm()
                form.feed(page.text)
                assert form.action.startswith(issuer + '/login-actions/authenticate?')
                target = urlsplit(form.action)
                # The browser sees HTTPS; this test talks directly to the HTTP backend.
                headers['Cookie'] = '; '.join(f'{c.name}={c.value}' for c in client.cookies.jar)
                result = client.post(base + target.path.removeprefix('/identity') + '?' + target.query,
                                     headers=headers, data={'username': 'owner', 'password': 'isolated-test-only'})
                assert result.status_code == 302
                callback = urlsplit(result.headers['location'])
                assert callback.hostname == host
                values = parse_qs(callback.query)
                assert values['state'] == [name]
                exchange = client.post(base + f'/realms/{realm}/protocol/openid-connect/token', headers=headers, data={
                    'grant_type': 'authorization_code', 'client_id': name, 'code': values['code'][0],
                    'redirect_uri': f'https://{host}/personal/callback', 'code_verifier': verifier})
                exchange.raise_for_status()
                import jwt
                # Routing probe only; signature validation is covered by OIDC service tests.
                claims = jwt.decode(exchange.json()['id_token'], options={'verify_signature': False})
                assert claims['iss'] == issuer
                assert claims['aud'] == name
                assert claims['nonce'] == name
        finally:
            client.delete(base + '/admin/realms/' + realm, headers=admin).raise_for_status()
