"""Disposable broker feasibility probe; never accepts an existing server URL.

Run with the configured project Python. Uses the active Docker context.
HTTP form/cookie simulation, not a JavaScript/rendering browser test.
Records accepted revocation behavior and exercises host recovery; prints no tokens/passwords.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import time
from pathlib import Path
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

IMAGE = 'quay.io/keycloak/keycloak@sha256:831330513f55695572286e521f94fcd3c7e285250ed5b848090265a33192f669'


def docker(*args):
    result = subprocess.run(['docker', *args], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError('Docker operation failed: ' + args[0])
    return result.stdout.strip()


class Form(HTMLParser):
    def __init__(self):
        super().__init__()
        self.action = ''

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form' and attrs.get('id') == 'kc-form-login':
            self.action = attrs['action']


def run():
    name = 'rokorag-advanced-lab-' + secrets.token_hex(6)
    password, secret = secrets.token_urlsafe(30), secrets.token_urlsafe(30)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    base = f'http://127.0.0.1:{port}/identity'
    callback = f'http://127.0.0.1:{port}/lab-callback'
    client = httpx.Client(timeout=15, trust_env=False)
    browsers = []
    created = False
    volume_created = False
    volume = name + '-data'
    browser_file = Path('.local/advanced-browser-lab.json')
    def emit(label, **values):
        print(json.dumps({'check': label, **values}), flush=True)

    try:
        docker('volume', 'create', volume)
        volume_created = True
        docker('run', '-d', '--name', name, '--label', 'rokorag.test=advanced-identity',
               '-p', f'127.0.0.1:{port}:8080', '-v', volume + ':/opt/keycloak/data',
               '-e', 'KC_BOOTSTRAP_ADMIN_USERNAME=lab-bootstrap',
               '-e', 'KC_BOOTSTRAP_ADMIN_PASSWORD=' + password,
               IMAGE, 'start-dev', '--http-relative-path=/identity', '--hostname=' + base)
        created = True
        for _ in range(90):
            try:
                if client.get(base + '/realms/master/.well-known/openid-configuration').status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError('Isolated Keycloak did not become reachable on loopback')
        def admin(method, path, value=None):
            token = client.post(base + '/realms/master/protocol/openid-connect/token', data={
                'grant_type': 'password', 'client_id': 'admin-cli',
                'username': 'lab-bootstrap', 'password': password})
            token.raise_for_status()
            response = client.request(method, base + '/admin/realms/' + path,
                headers={'Authorization': 'Bearer ' + token.json()['access_token']}, json=value)
            if response.status_code >= 400:
                raise RuntimeError(f'Admin operation {method} {path} failed: {response.status_code}')
            return response.json() if response.content else None
        def app_client(cid, **extra):
            return {'clientId': cid, 'publicClient': True, 'standardFlowEnabled': True,
                    'redirectUris': [callback], 'fullScopeAllowed': True, **extra}
        admin('POST', '', {'realm': 'rokorag', 'enabled': True, 'sslRequired': 'none',
            'registrationAllowed': False,
            'roles': {'realm': [{'name': r} for r in ['rokorag-identity-admin', 'pipeline', 'indexing']]},
            'clients': [app_client('console'), app_client('master-broker', publicClient=False, secret=secret,
                redirectUris=[base + '/realms/master/broker/rokorag/endpoint'])],
            'users': [{'username': u, 'enabled': True, 'emailVerified': True,
                       'firstName': 'Lab', 'lastName': u, 'email': u + '@example.test',
                       'realmRoles': roles, 'credentials': [{'type': 'password', 'value': password}]}
                      for u, roles in [('owner', ['rokorag-identity-admin']), ('pipeline', ['pipeline']),
                                       ('indexing', ['indexing']), ('ordinary', [])]]})
        admin('PUT', 'master', {'sslRequired': 'none', 'eventsEnabled': True, 'adminEventsEnabled': True})
        admin('POST', 'master/clients', app_client('advanced-probe'))
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from console.services.identity_bootstrap_service import KeycloakAdminClient
        provisioner = KeycloakAdminClient(base, 'lab-bootstrap', password)
        for _ in range(2):
            provisioner.configure_advanced_administration(base, backchannel_url='http://localhost:8080/identity')
        _, console_clients = provisioner._request('GET', '/admin/realms/master/clients?clientId=security-admin-console', expected={200})
        override = console_clients[0]['authenticationFlowBindingOverrides']
        _, probe_clients = provisioner._request('GET', '/admin/realms/master/clients?clientId=advanced-probe', expected={200})
        provisioner._request('PUT', '/admin/realms/master/clients/' + probe_clients[0]['id'],
                            {'authenticationFlowBindingOverrides': override}, expected={204})
        def login(browser, realm, cid, username=None):
            verifier = secrets.token_urlsafe(48)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
            state = secrets.token_urlsafe(24)
            params = {'client_id': cid, 'redirect_uri': callback, 'response_type': 'code',
                'scope': 'openid', 'state': state, 'nonce': secrets.token_urlsafe(24),
                'code_challenge': challenge, 'code_challenge_method': 'S256'}
            response = browser.get(base + f'/realms/{realm}/protocol/openid-connect/auth?' + urlencode(params))
            prompts = 0
            for _ in range(20):
                # Browsers treat localhost as trustworthy; http.cookiejar does
                # not send Secure cookies on HTTP. This loopback-only probe
                # emulates that behavior, not production TLS enforcement.
                for cookie in browser.cookies.jar:
                    cookie.secure = False
                if response.is_redirect:
                    location = response.headers['location']
                    if location.startswith(callback + '?'):
                        query = parse_qs(urlsplit(location).query)
                        assert query.get('state') == [state]
                        assert 'code' in query, 'Authorization callback denied'
                        token = browser.post(base + f'/realms/{realm}/protocol/openid-connect/token', data={
                            'grant_type': 'authorization_code', 'client_id': cid, 'code': query['code'][0],
                            'redirect_uri': callback, 'code_verifier': verifier})
                        token.raise_for_status()
                        return token.json(), prompts
                    assert location.startswith(base + '/'), 'Unexpected redirect origin'
                    response = browser.get(location)
                else:
                    form = Form()
                    form.feed(response.text)
                    if not form.action or username is None:
                        errors = re.findall(r'<(?:span|p)[^>]*class="[^"]*(?:error|instruction)[^"]*"[^>]*>([^<]*)', response.text)
                        emit('interactive_error', messages=errors)
                        raise RuntimeError(f'Unexpected interactive page: HTTP {response.status_code}, login_form={bool(form.action)}')
                    assert form.action.startswith(base + '/')
                    prompts += 1
                    response = browser.post(form.action, data={'username': username, 'password': password})
            raise RuntimeError('Redirect limit exceeded')
        owner = None
        for username in ['owner', 'pipeline', 'indexing', 'ordinary']:
            browser = httpx.Client(timeout=15, trust_env=False)
            browsers.append(browser)
            _, prompts = login(browser, 'rokorag', 'console', username)
            tokens, advanced_prompts = login(browser, 'master', 'advanced-probe')
            status = client.get(base + '/admin/realms', headers={
                'Authorization': 'Bearer ' + tokens['access_token']}).status_code
            assert status == (200 if username == 'owner' else 403), f'Unexpected access for {username}: {status}'
            assert advanced_prompts == 0
            emit('brokered_access', user=username, initial_prompts=prompts,
                 advanced_prompts=advanced_prompts, admin_status=status)
            if username == 'owner':
                owner = (browser, tokens)
        source = admin('GET', 'rokorag/users?username=owner&exact=true')[0]
        users = admin('GET', 'master/users?username=rokorag.' + source['id'] + '&exact=true')
        assert len(users) == 1
        credentials = admin('GET', 'master/users/' + users[0]['id'] + '/credentials')
        assert not credentials
        emit('master_credentials', count=len(credentials))
        if os.environ.get('ROKORAG_LAB_BROWSER') == '1':
            browser_file.parent.mkdir(exist_ok=True)
            browser_file.write_text(json.dumps({'base': base, 'username': 'owner', 'password': password}))
            emit('browser_window', seconds=240)
            for _ in range(8):
                time.sleep(30)
        source = admin('GET', 'rokorag/users?username=owner&exact=true')[0]
        role = admin('GET', 'rokorag/roles/rokorag-identity-admin')
        admin('DELETE', 'rokorag/users/' + source['id'] + '/role-mappings/realm', [role])
        started = time.monotonic()
        time.sleep(35)
        emit('revocation_wait', elapsed_seconds=35)
        time.sleep(30)
        browser, tokens = owner
        def access(token):
            return client.get(base + '/admin/realms', headers={'Authorization': 'Bearer ' + token}).status_code
        old_status = access(tokens['access_token'])
        fresh = browser.post(base + '/realms/master/protocol/openid-connect/token', data={
            'grant_type': 'refresh_token', 'client_id': 'advanced-probe', 'refresh_token': tokens['refresh_token']})
        fresh_status = access(fresh.json()['access_token']) if fresh.status_code == 200 else fresh.status_code
        mapped = admin('GET', 'master/users/' + users[0]['id'] + '/role-mappings/realm')
        emit('revocation_gate', elapsed_seconds=round(time.monotonic() - started, 1),
             existing_token_status=old_status, refreshed_token_status=fresh_status,
             master_admin_role_retained=any(r['name'] == 'admin' for r in mapped))
        if old_status == 200 or fresh_status == 200:
            emit('accepted_limitation', reason='Source-role removal alone does not revoke master sessions within 60 seconds.')
            # Accepted limitation: proceed with explicit revocation testing.
            master_role = admin('GET', 'master/roles/admin')
            admin('DELETE', 'master/users/' + users[0]['id'] + '/role-mappings/realm', [master_role])
            admin('POST', 'master/users/' + users[0]['id'] + '/logout')
            refreshed = browser.post(base + '/realms/master/protocol/openid-connect/token', data={
                'grant_type': 'refresh_token', 'client_id': 'advanced-probe', 'refresh_token': fresh.json()['refresh_token']})
            assert refreshed.status_code == 400
            tokens, prompts = login(browser, 'master', 'advanced-probe')
            assert access(tokens['access_token']) == 403
            emit('explicit_revocation', refresh_status=refreshed.status_code, new_login_admin_status=403)
        from console.services.identity_maintenance import (configure_policy, create_client,
                                                           effective_roles, management_clients,
                                                           verify_scope)
        from uuid import uuid4
        maintenance = {'client_id': 'rokorag-host-maintenance-' + uuid4().hex,
                       'client_secret': secrets.token_urlsafe(40)}
        provisioner.configure_identity_administration()
        create_client(provisioner, maintenance)
        machine = KeycloakAdminClient(base, '', '', **maintenance)
        _, found = machine._request('GET', '/admin/realms/master/clients?clientId=' +
                                    maintenance['client_id'], expected={200})
        _, account = machine._request('GET', '/admin/realms/master/clients/' + found[0]['id'] +
                                      '/service-account-user', expected={200})
        for realm, management in management_clients(machine).items():
            assert 'impersonation' not in effective_roles(machine, account['id'], management), realm
        verify_scope(machine)  # Realm creation and self-impersonation must be refused.
        machine.configure_audit_history()
        machine.configure_identity_administration()
        machine.grant_identity_administrator(source['id'])
        configure_policy(machine, require_totp=True)
        configure_policy(machine, require_totp=True)
        for realm in ('master', 'rokorag'):
            assert 'length(14)' in admin('GET', realm)['passwordPolicy']
            assert admin('GET', realm)['browserFlow'] == 'rokorag-local-mfa'
        # Password policy is enforced by Keycloak, not just the installer.
        short = client.put(base + '/admin/realms/rokorag/users/' + source['id'] + '/reset-password',
            headers={'Authorization': 'Bearer ' + machine._token()},
            json={'type': 'password', 'value': 'too-short', 'temporary': False})
        assert short.status_code == 400
        from console.services.identity_maintenance import configure_realm_hardening
        assert sorted(configure_realm_hardening(machine)) == ['master', 'rokorag']
        assert configure_realm_hardening(machine) == []  # Applied once.
        for realm in ('master', 'rokorag'):
            hardened = admin('GET', realm)
            assert hardened['bruteForceProtected'] and not hardened['permanentLockout']
            assert hardened['ssoSessionIdleTimeout'] == 1800 and hardened['ssoSessionMaxLifespan'] == 43200
        emit('maintenance_permissions', verified=True, password_policy=True,
             realm_creation_refused=True, impersonation_withheld=True,
             brute_force=True, session_limits=True)
        # Break the broker, then exercise the documented offline bootstrap path.
        provider_path = 'master/identity-provider/instances/rokorag-administrators'
        admin('PUT', provider_path, {**admin('GET', provider_path), 'enabled': False})
        docker('stop', name)
        recovery_id = 'lab-recovery-' + secrets.token_hex(4)
        recovery_secret = secrets.token_urlsafe(32)
        docker('run', '--rm', '-v', volume + ':/opt/keycloak/data',
               '-e', 'LAB_RECOVERY_SECRET=' + recovery_secret, IMAGE,
               'bootstrap-admin', 'service', '--db=dev-file', '--client-id=' + recovery_id,
               '--client-secret:env=LAB_RECOVERY_SECRET')
        docker('start', name)
        for _ in range(90):
            try:
                if client.get(base + '/realms/master/.well-known/openid-configuration').status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError('Recovery restart did not become ready')
        response = client.post(base + '/realms/master/protocol/openid-connect/token', data={
            'grant_type': 'client_credentials', 'client_id': recovery_id, 'client_secret': recovery_secret})
        response.raise_for_status()
        recovered = KeycloakAdminClient(base, '', '')
        recovered._access_token = response.json()['access_token']
        recovered.configure_advanced_administration(base, backchannel_url='http://localhost:8080/identity')
        _, temporary = recovered._request('GET', '/admin/realms/master/clients?clientId=' + recovery_id, expected={200})
        recovered._request('DELETE', '/admin/realms/master/clients/' + temporary[0]['id'], expected={204})
        assert not admin('GET', 'master/clients?clientId=' + recovery_id)
        assert admin('GET', provider_path)['enabled']
        emit('offline_recovery', broker_repaired=True, temporary_client_removed=True)
        return 0
    finally:
        if os.environ.get('ROKORAG_LAB_BROWSER') == '1':
            browser_file.unlink(missing_ok=True)
        for browser in browsers:
            browser.close()
        client.close()
        if created:
            docker('rm', '-f', '-v', name)
            emit('cleanup', removed_container=True)
        if volume_created:
            docker('volume', 'rm', volume)
            emit('cleanup', removed_volume=True)


if __name__ == '__main__':
    raise SystemExit(run())
