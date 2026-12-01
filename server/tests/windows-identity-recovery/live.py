"""Exercise the Windows recovery client against an isolated Keycloak in a WSLC session.

Run main with the session containing the packaged Keycloak image. It starts and
removes its own loopback container, creates one human realm administrator and
drives fresh browser sign-ins over HTTP. Existing realms and accounts are never used.
"""
import argparse
import base64
import hashlib
import hmac
import json
from html.parser import HTMLParser
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from console.services.identity_bootstrap_service import KeycloakAdminClient
from console.services.identity_maintenance import configure_policy


class LoginForm(HTMLParser):
    """Collect the Keycloak form target and submitted control values from one HTML page."""

    def __init__(self, html):
        super().__init__()
        self.action = ''
        self.inside = False
        self.inputs = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        """Remember named inputs and the form action needed to submit this page."""
        attrs = dict(attrs)
        if tag == 'form' and not self.action and attrs.get('action'):
            self.action = attrs['action']
            self.inside = True
        if self.inside and tag == 'input' and attrs.get('name') and attrs.get('type') not in ('button', 'submit'):
            self.inputs[attrs['name']] = attrs.get('value') or ''

    def handle_endtag(self, tag):
        """Ignore secondary navigation forms after the main sign-in form."""
        if tag == 'form':
            self.inside = False


used_counters = {}


def otp(secret):
    """Return the current six-digit code for the test realm's default SHA-1 TOTP policy."""
    counter = int(time.time()) // 30
    # A fresh sign-in must use a fresh code even immediately after enrollment.
    if used_counters.get(secret) == counter:
        time.sleep((counter + 1) * 30 - time.time() + 0.1)
        counter = int(time.time()) // 30
    used_counters[secret] = counter
    digest = hmac.new(secret.encode(), counter.to_bytes(8, 'big'), hashlib.sha1).digest()
    # HOTP dynamic truncation uses the low nibble as an offset and clears the sign bit.
    offset = digest[-1] & 15
    value = int.from_bytes(digest[offset:offset + 4], 'big') & 0x7fffffff
    return f'{value % 1_000_000:06d}'


def login(base, password, device=None, new_password=None, *, expect_rejection=False):
    """Return enrolled device and prompts, or verify a rejected password on the actual login form."""
    callback = base + '/lab-callback'
    seen = set()
    with httpx.Client(trust_env=False, timeout=15) as browser:
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        page = browser.get(base + '/realms/rokorag/protocol/openid-connect/auth', params={
            'client_id': 'lab-console', 'response_type': 'code', 'redirect_uri': callback,
            'scope': 'openid', 'code_challenge': challenge, 'code_challenge_method': 'S256'})
        # Allow redirects between password, OTP and required actions; guard against a login loop.
        for _ in range(20):
            # The isolated HTTP loopback fixture emulates browser handling of secure localhost cookies.
            for cookie in browser.cookies.jar:
                cookie.secure = False
            if page.is_redirect:
                target = urljoin(str(page.url), page.headers['location'])
                if target.startswith(callback + '?') and 'code' in parse_qs(urlsplit(target).query):
                    assert not expect_rejection, 'Old password still signed in'
                    return device, seen
                assert target.startswith(base + '/')
                page = browser.get(target)
                continue
            if page.is_error:
                raise RuntimeError(f'Keycloak rejected a sign-in step (HTTP {page.status_code}, after {sorted(seen)})')
            form = LoginForm(page.text)
            fields = form.inputs
            if 'totpSecret' in fields:
                device = fields['totpSecret']
                fields.update(totp=otp(device), userLabel='Test phone')
                seen.add('enroll')
            elif 'password-new' in fields:
                assert new_password, 'Unexpected password change requirement'
                fields.update({'password-new': new_password, 'password-confirm': new_password})
                seen.add('change')
            elif 'otp' in fields:
                assert device, 'Lost device was requested'
                if 'otp' in seen:
                    raise RuntimeError('Keycloak rejected the fresh authenticator code')
                fields['otp'] = otp(device)
                seen.add('otp')
            elif 'password' in fields:
                if expect_rejection and 'password' in seen and 'invalid username or password' in page.text.lower():
                    return None, {'rejected'}
                fields.update(username='owner', password=password)
                seen.add('password')
            else:
                raise RuntimeError('Unrecognized Keycloak sign-in page')
            assert form.action.startswith(base + '/')
            page = browser.post(form.action, data=fields)
    raise RuntimeError(f'Fresh sign-in did not reach the callback after prompts {sorted(seen)}')


def exercise(base, bootstrap):
    """Provision one lab realm and verify recovery, enrollment and subsequent authentication."""
    password = secrets.token_urlsafe(24)
    secret = secrets.token_urlsafe(32)
    with httpx.Client(base_url=base, trust_env=False, timeout=15) as api:
        token = api.post('/realms/master/protocol/openid-connect/token', data={
            'grant_type': 'password', 'client_id': 'admin-cli', 'username': 'bootstrap', 'password': bootstrap})
        token.raise_for_status()
        api.headers['Authorization'] = 'Bearer ' + token.json()['access_token']

        def admin(method, path, data=None):
            """Issue one lab provisioning request and return its decoded result, if any."""
            response = api.request(method, '/admin/realms' + path, json=data)
            response.raise_for_status()
            return response.json() if response.content else None

        admin('POST', '', {'realm': 'rokorag', 'enabled': True, 'sslRequired': 'none',
            'otpPolicyCodeReusable': True, 'passwordPolicy': 'length(14)',
            'roles': {'realm': [{'name': 'rokorag-identity-admin'}]},
            'clients': [{'clientId': 'lab-console', 'publicClient': True, 'standardFlowEnabled': True,
                         'directAccessGrantsEnabled': True, 'redirectUris': [base + '/lab-callback']}],
            'users': [{'username': 'owner', 'enabled': True, 'firstName': 'Lab', 'lastName': 'Owner',
                       'email': 'owner@example.test', 'emailVerified': True, 'requiredActions': ['CONFIGURE_TOTP'],
                       'realmRoles': ['rokorag-identity-admin'], 'credentials': [{'type': 'password', 'value': password}]}]})
        admin('POST', '/master/clients', {'clientId': 'recovery-test', 'secret': secret, 'enabled': True,
              'publicClient': False, 'clientAuthenticatorType': 'client-secret',
              'serviceAccountsEnabled': True, 'protocol': 'openid-connect'})
        client_id = admin('GET', '/master/clients?clientId=recovery-test')[0]['id']
        service = admin('GET', f'/master/clients/{client_id}/service-account-user')['id']
        realm_client = admin('GET', '/master/clients?clientId=rokorag-realm')[0]['id']
        roles = [admin('GET', f'/master/clients/{realm_client}/roles/{role}')
                 for role in ('manage-users', 'view-users', 'view-realm', 'query-users', 'view-identity-providers')]
        admin('POST', f'/master/users/{service}/role-mappings/clients/{realm_client}', roles)
        # Use the deployed required-TOTP browser flow, including its execution order.
        configure_policy(KeycloakAdminClient(base, 'bootstrap', bootstrap))
        check = api.post('/realms/master/protocol/openid-connect/token', data={'grant_type': 'client_credentials',
                         'client_id': 'recovery-test', 'client_secret': secret}, headers={'Authorization': ''})
        if check.is_error:
            raise RuntimeError(f'Lab maintenance credential setup failed: {check.status_code} {check.json().get("error")}')
        device, prompts = login(base, password)
        assert 'enroll' in prompts
        driver = Path(__file__).parent / 'bin/Release/net10.0-windows/RokoRAG.IdentityRecovery.Tests.exe'
        with subprocess.Popen([driver, '--lab'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
            def send(data):
                """Pass secrets over stdin and return only the test helper's structured response."""
                process.stdin.write(json.dumps(data) + '\n')
                process.stdin.flush()

            try:
                send({'origin': base + '/', 'secret': secret})
                for mode in ('otp', 'password', 'both'):
                    send({'operation': 'lookup', 'username': 'owner'})
                    answer = json.loads(process.stdout.readline())
                    assert 'result' in answer, answer.get('error')
                    account = answer['result']
                    assert len(account['factors']) == 1
                    old_password = password
                    temporary = secrets.token_urlsafe(24) if mode != 'otp' else None
                    send({'operation': 'apply', 'username': 'owner', 'mode': mode, 'password': temporary,
                          'factor': account['factors'][0]['id'] if mode != 'password' else None})
                    reply = json.loads(process.stdout.readline())
                    assert reply.get('result', {}).get('completed'), reply.get('error', 'Recovery failed')
                    password = secrets.token_urlsafe(24) if temporary else password
                    device, prompts = login(base, temporary or password, device if mode == 'password' else None, password)
                    assert ('enroll' in prompts) == (mode != 'password')
                    assert ('change' in prompts) == (mode != 'otp')
                    _, prompts = login(base, password, device)
                    assert prompts == {'password', 'otp'}
                    if temporary:
                        _, prompts = login(base, old_password, expect_rejection=True)
                        assert prompts == {'rejected'}
                    print(f'{mode}: recovery and fresh password + OTP sign-in passed', flush=True)
            finally:
                process.stdin.close()


def main():
    """Start an ephemeral WSLC lab, run the sign-in scenarios, and remove the lab on exit."""
    parser = argparse.ArgumentParser()
    parser.add_argument('--session', required=True)
    args = parser.parse_args()
    cli = ['wslc', '--session', args.session]
    installed = json.loads(subprocess.check_output(cli + ['inspect', args.session + '-keycloak']))
    image = installed[0]['Config']['Image']
    name = 'recovery-lab-' + secrets.token_hex(6)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    base = f'http://127.0.0.1:{port}/identity'
    bootstrap = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory() as temp:
        env = Path(temp) / 'lab.env'
        env.write_text('KC_BOOTSTRAP_ADMIN_USERNAME=bootstrap\nKC_BOOTSTRAP_ADMIN_PASSWORD=' + bootstrap)
        subprocess.run(cli + ['run', '-d', '--name', name, '-p', f'127.0.0.1:{port}:8080',
                       '--env-file', str(env), '--entrypoint', '/opt/keycloak/bin/kc.sh', image, 'start-dev',
                       '--db=dev-file', '--http-relative-path=/identity', '--hostname=' + base], check=True, stdout=subprocess.DEVNULL)
    try:
        # Cold Keycloak startup on a small evaluation VM can take over a minute.
        with httpx.Client(trust_env=False) as client:
            for _ in range(120):
                try:
                    if client.get(base + '/realms/master/.well-known/openid-configuration').status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                state = json.loads(subprocess.check_output(cli + ['inspect', name]))[0]['State']
                if not state['Running']:
                    logs = subprocess.check_output(cli + ['logs', name], text=True, stderr=subprocess.STDOUT)
                    raise RuntimeError('Lab Keycloak exited: ' + logs.replace(bootstrap, '[redacted]')[-1800:])
                time.sleep(1)
            else:
                raise RuntimeError('Disposable WSLC Keycloak did not become ready')
        exercise(base, bootstrap)
    finally:
        subprocess.run(cli + ['remove', '--force', name], check=True, stdout=subprocess.DEVNULL)


if __name__ == '__main__':
    main()
