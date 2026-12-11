"""Permission boundaries and durable initial grants against the packaged Keycloak."""
import base64
import hashlib
import json
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
import psycopg
import pytest

from tests.test_keycloak_audit import live_keycloak
from console.services.identity_bootstrap_service import (
    PIPELINE_ADMIN_ROLE, IDENTITY_ADMIN_ROLE, IdentityBootstrapRepository, IdentityBootstrapService,
    IdentityBootstrapError, KeycloakAdminClient, LocalIdentityInput,
)
from console.services.identity_maintenance import grant_pending_identity_administrator
from console.services.identity_install import provision
from console.services.navigation_service import NavigationService
from console.services.oidc_auth_service import Principal, OidcSessionRepository
from scripts.setup.administrator import ensure_administrator


# Applied in order by the live acceptance tests. 010 is created by the shared
# live_keycloak fixture, so it is deliberately absent here.
ADMIN_MIGRATIONS = ('002_identity_bootstrap.sql', '003_identity_setup_claim.sql', '004_console_oidc_sessions.sql',
                    '005_authenticated_setup.sql', '006_server_identity_setup.sql', '007_personal_authorization.sql',
                    '009_audit_session_identity.sql',
                    '011_identity_administration.sql', '012_application_roles.sql',
                    '013_local_identity_recovery.sql', '014_identity_retirement.sql',
                    '015_personal_client_provisioning.sql')


def test_live_empty_realm_recovery_and_interrupted_grant(live_keycloak):
    """
    GIVEN the identity administration case configured with admin and migrations.
    WHEN connection.execute() runs.
    THEN provision(service, 'status')['status'] equals 'local_recovery_required' and
      IdentityBootstrapError is raised.
    """
    base, dsn, _, _ = live_keycloak
    admin = KeycloakAdminClient(base, 'test-admin', 'isolated-test-only')
    admin.provision_base_realm('http://localhost:9999', 'isolated-client-secret')
    migrations = Path(__file__).parents[1] / 'deployment/sql/migrations/admin'
    with psycopg.connect(dsn, autocommit=True) as connection:
        for migration in ADMIN_MIGRATIONS:
            connection.execute((migrations / migration).read_text().split('-- migrate:down')[0])
        connection.execute("INSERT INTO admin.identity_bootstrap(singleton,status,identity_mode,completed_at, "
                           "initial_identity_subject,identity_admin_granted_at) VALUES(true,'complete','local',now(),%s,now())",
                           (str(uuid4()),))
    repository = IdentityBootstrapRepository(dsn)
    service = IdentityBootstrapService(repository, admin, environment='development',
        console_public_url='http://localhost:9999', console_client_secret='isolated-client-secret')
    assert provision(service, 'status')['status'] == 'local_recovery_required'
    values = {'username': 'replacement', 'email': 'replacement@example.test', 'password': 'isolated-password-12345'}
    with patch.object(repository, 'grant_initial_identity_administrator', side_effect=IdentityBootstrapError('interrupted')):
        with pytest.raises(IdentityBootstrapError, match='interrupted'):
            provision(service, 'create', values)
    subject = admin.recovery_account_subject(repository.get().local_recovery_account)
    _, account = admin._request('GET', '/admin/realms/rokorag/users/' + subject, expected={200})
    assert account['username'] == 'replacement'
    assert {'UPDATE_PASSWORD', 'CONFIGURE_TOTP'}.issubset(account['requiredActions'])
    assert provision(service, 'status')['status'] == 'awaiting_login_verification'
    assert provision(service, 'status')['status'] == 'awaiting_login_verification'
    assert repository.get().initial_identity_subject == subject
    _, roles = admin._request('GET', '/admin/realms/rokorag/users/' + subject + '/role-mappings/realm', expected={200})
    from shared.permissions import APPLICATION_ROLES
    assert APPLICATION_ROLES.issubset({role['name'] for role in roles})
    # Required actions were asserted above. Complete them administratively only
    # in this isolated fixture to exercise the recovered account's OIDC claims.
    admin._request('PUT', '/admin/realms/rokorag', {'sslRequired': 'none'}, expected={204})
    admin._request('PUT', '/admin/realms/rokorag/users/' + subject,
                   {'requiredActions': [], 'firstName': 'Recovery', 'lastName': 'Test', 'emailVerified': True}, expected={204})
    admin._request('PUT', '/admin/realms/rokorag/users/' + subject + '/reset-password',
                   {'type': 'password', 'value': values['password'], 'temporary': False}, expected={204})
    with httpx.Client(timeout=15) as browser:
        token = browser_login(browser, base, 'replacement')
    import json
    claims = json.loads(base64.urlsafe_b64decode(token.split('.')[1] + '=='))
    assert APPLICATION_ROLES.issubset(claims['realm_access']['roles'])
    admin._request('PUT', '/admin/realms/rokorag/users/' + subject, {'enabled': False}, expected={204})
    assert admin.local_recovery_inventory() == 'existing'
    admin._request('DELETE', '/admin/realms/rokorag/users/' + subject, expected={204})
    admin._request('POST', '/admin/realms/rokorag/identity-provider/instances',
                   {'alias': 'organization', 'providerId': 'oidc', 'enabled': False, 'config': {}}, expected={201})
    assert provision(service, 'status')['status'] == 'federation_repair_required'
    admin._request('DELETE', '/admin/realms/rokorag/identity-provider/instances/organization', expected={204})
    import os
    if image := os.environ.get('ROKORAG_TEST_CONSOLE_IMAGE'):
        verify_recovery_container(live_keycloak, image)


def verify_recovery_container(live, image):
    """Exercise setup's actual stdin and mounted-secret invocation."""
    import io
    import json
    import subprocess
    import tarfile
    _, _, command, network = live
    name = network + '-recovery'
    mapping = json.dumps({
        'DATABASE_URL': 'postgresql://postgres:@@SECRET:POSTGRES_PASSWORD@@@postgres:5432/audit_test',
        'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD': '@@SECRET:KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD@@',
        'CONSOLE_OIDC_CLIENT_SECRET': '@@SECRET:CONSOLE_OIDC_CLIENT_SECRET@@'})

    class Docker:
        def run(self, *args, input=None):
            if args[0] == 'ps':
                return name
            result = subprocess.run(command + list(args), input=input, capture_output=True, text=True, timeout=90)
            assert result.returncode == 0, result.stderr
            return result.stdout

    docker = Docker()
    try:
        docker.run('run', '-d', '--name', name, '--network', network, '--tmpfs', '/run/secrets',
                   '--entrypoint', '/bin/sleep', '-e', 'ROKORAG_SECRET_ENV=' + mapping,
                   '-e', 'KEYCLOAK_URL=http://' + network + '-kc:8080',
                   '-e', 'KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME=test-admin',
                   '-e', 'CONSOLE_PUBLIC_URL=http://localhost:9999',
                   '-e', 'OAUTH2_PROXY_PUBLIC_URL=http://localhost:9998',
                   '-e', 'BIFROST_PUBLIC_URL=http://localhost:9997', image, '600')
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode='w') as tar:
            for key, value in {'POSTGRES_PASSWORD': b'isolated-test-only',
                               'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD': b'isolated-test-only',
                               'CONSOLE_OIDC_CLIENT_SECRET': b'isolated-client-secret'}.items():
                info = tarfile.TarInfo('run/secrets/' + key)
                info.size, info.mode = len(value), 0o444
                tar.addfile(info, io.BytesIO(value))
        subprocess.run(command + ['exec', '-i', '--user', '0', name, 'tar', '-xf', '-', '-C', '/'],
                       input=archive.getvalue(), check=True, capture_output=True, timeout=30)
        config = {'stack': 'isolated', 'settings': {'CONSOLE_PUBLIC_URL': 'http://localhost:9999'}}
        ensure_administrator(docker, config, read=Mock(side_effect=['container-admin', 'container@example.test']),
                             password=Mock(return_value='isolated-password-12345'))
        ensure_administrator(docker, config, unattended=True)
    finally:
        subprocess.run(command + ['rm', '-f', '-v', name], capture_output=True, timeout=30)


def test_roles_are_independent_and_identity_link_is_not_public(monkeypatch):
    """
    GIVEN the identity administration fixtures used by this case.
    WHEN frozenset() runs.
    THEN roles are independent and identity link is not public.
    """
    for name in ('SIGNOZ_PUBLIC_URL', 'KEYCLOAK_PUBLIC_URL', 'TRAEFIK_DASHBOARD_PUBLIC_URL'):
        monkeypatch.setenv(name, 'https://example.test/identity')
    for roles, rag, identity in (([], False, False), ([PIPELINE_ADMIN_ROLE], True, False),
            (['rokorag-indexing-admin'], False, False),
            ([IDENTITY_ADMIN_ROLE], False, True), ([PIPELINE_ADMIN_ROLE, IDENTITY_ADMIN_ROLE], True, True)):
        principal = Principal('subject', 'person', None, frozenset(roles))
        assert principal.is_pipeline_administrator == rag
        assert principal.is_identity_administrator == identity
        links = {link.key: link for link in NavigationService().links(identity_administrator=identity)}
        assert ('keycloak' in links) == identity
        assert ('keycloak-advanced' in links) == identity
        if identity:
            assert links['keycloak'].url == 'https://example.test/identity/admin/master/console/#/rokorag/users'
            assert links['keycloak-advanced'].url == 'https://example.test/identity/admin/master/console/#/master'


def test_upgrade_selects_verified_subject_without_password(capsys, monkeypatch):
    """
    GIVEN the identity administration fixtures used by this case.
    WHEN docker.run() runs.
    THEN upgrade selects verified subject without password.
    """
    monkeypatch.setattr('scripts.deployment.identity_maintenance.call',
        lambda docker, config, action, values=None: json.loads(docker.run('maintenance', action, input=json.dumps(values or {}))))
    import json
    docker = Mock()
    docker.run.side_effect = ['container', json.dumps({'status': 'identity_admin_selection_required'}),
        json.dumps({'status': 'identity_admin_candidate', 'account': {'id': 'chosen-id', 'username': 'owner', 'email': 'owner@example.test'}}),
        json.dumps({'status': 'complete'})]
    password = Mock(side_effect=AssertionError('An existing password must not be requested'))
    ensure_administrator(docker, {'stack': 'test'}, read=Mock(side_effect=['owner', 'yes']), password=password)
    assert docker.run.call_args.args[-1] == 'grant-identity-administrator'
    assert json.loads(docker.run.call_args.kwargs['input']) == {'subject': 'chosen-id'}
    assert 'chosen-id' in capsys.readouterr().out


def test_unattended_upgrade_requires_selection(monkeypatch):
    """
    GIVEN the identity administration fixtures used by this case.
    WHEN docker.run() runs.
    THEN unattended upgrade requires selection.
    """
    monkeypatch.setattr('scripts.deployment.identity_maintenance.call',
        lambda docker, config, action, values=None: json.loads(docker.run('maintenance', action, input=json.dumps(values or {}))))
    docker = Mock()
    docker.run.side_effect = ['container', '{"status":"identity_admin_selection_required"}']
    with pytest.raises(ValueError, match='one-time account selection'):
        ensure_administrator(docker, {'stack': 'test'}, unattended=True)
    assert docker.run.call_count == 2


def test_identity_only_account_cannot_enter_rag_console():
    """
    GIVEN the identity administration case configured with identity and auth.
    WHEN the client sends GET /admin/ai.
    THEN identity only account cannot enter rag console.
    """
    from fastapi.testclient import TestClient
    from console.main import app
    from console.services.identity_bootstrap_service import IdentityBootstrapState
    identity = Mock()
    identity.get_state.return_value = IdentityBootstrapState(status='complete', identity_mode='local')
    auth = Mock()
    auth.authenticate.return_value = Principal('identity-user', 'identity', None, frozenset({IDENTITY_ADMIN_ROLE}),
                                               'https://identity.example.test/realms/rokorag', str(uuid4()))
    with patch('console.main.identity_bootstrap_service', return_value=identity), \
            patch('console.main.oidc_auth_service', return_value=auth), \
            patch('console.main.record_audit', new_callable=AsyncMock), TestClient(app) as browser:
        assert browser.get('/admin/ai').status_code == 403
        assert browser.get('/admin/folders').status_code == 403


class LoginForm(HTMLParser):
    action = ''

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form' and attrs.get('id') == 'kc-form-login':
            self.action = attrs['action']


def browser_login(browser, base, username=None, *, admin_console=False, tokens=False, auth_service=None):
    """Real authorization-code/PKCE flow, including the shared browser SSO cookie."""
    verifier = 'isolated-browser-code-verifier-abcdefghijklmnopqrstuvwxyz0123456789'
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    client = 'security-admin-console' if admin_console else 'rokorag-console'
    redirect = base + '/admin/rokorag/console/' if admin_console else 'http://localhost:9999/auth/callback'
    if auth_service:
        start = auth_service.begin_login('/')
        response = browser.get(start.authorization_url)
    else:
        response = browser.get(base + '/realms/rokorag/protocol/openid-connect/auth', params={
            'client_id': client, 'redirect_uri': redirect, 'response_type': 'code', 'scope': 'openid',
            'state': 'isolated-state', 'nonce': 'isolated-nonce', 'code_challenge': challenge,
            'code_challenge_method': 'S256'})
    for _ in range(10):
        # This isolated fixture uses loopback HTTP. Keycloak marks some cookies
        # Secure even there; emulate browser localhost cookie handling in httpx.
        for cookie in browser.cookies.jar:
            cookie.secure = False
        if response.is_redirect:
            location = response.headers['location']
            if location.startswith(redirect) and 'code=' in location:
                code = parse_qs(urlsplit(location).query)['code'][0]
                break
            response = browser.get(location)
        else:
            assert username is not None, 'SSO unexpectedly requested another login'
            form = LoginForm()
            form.feed(response.text)
            assert form.action, 'Expected Keycloak login form'
            response = browser.post(form.action, data={'username': username, 'password': 'isolated-password-12345'})
            username = None
    else:
        pytest.fail('Keycloak did not complete browser authentication')
    if auth_service:
        state = parse_qs(urlsplit(location).query)['state'][0]
        return auth_service.complete_login(start.transaction_token, state, code)
    data = {'grant_type': 'authorization_code', 'client_id': client, 'redirect_uri': redirect,
            'code': code, 'code_verifier': verifier}
    if not admin_console:
        data['client_secret'] = 'isolated-client-secret'
    response = browser.post(base + '/realms/rokorag/protocol/openid-connect/token', data=data)
    assert response.status_code == 200
    return response.json() if tokens else response.json()['access_token']


def test_live_identity_permissions_sso_upgrade_and_retry(live_keycloak):
    """
    GIVEN the identity administration case configured with admin and roles.
    WHEN browser.get() runs.
    THEN status_code equals 200 if permitted else 403 and status_code appears in (401,
      403).
    """
    base, dsn, _, _ = live_keycloak
    admin = KeycloakAdminClient(base, 'test-admin', 'isolated-test-only')
    admin.provision_base_realm('http://localhost:9999', 'isolated-client-secret')
    admin._request('PUT', '/admin/realms/rokorag', {'sslRequired': 'none'}, expected={204})
    admin._request('POST', '/admin/realms', {'realm': 'unrelated', 'enabled': True}, expected={201})
    roles = {}
    for name in (PIPELINE_ADMIN_ROLE, IDENTITY_ADMIN_ROLE):
        _, roles[name] = admin._request('GET', '/admin/realms/rokorag/roles/' + name, expected={200})

    accounts = {}
    for name, assigned in (('both', [PIPELINE_ADMIN_ROLE, IDENTITY_ADMIN_ROLE]), ('rag', [PIPELINE_ADMIN_ROLE]),
                           ('identity', [IDENTITY_ADMIN_ROLE]), ('ordinary', [])):
        admin._request('POST', '/admin/realms/rokorag/users', {'username': name, 'enabled': True,
            'emailVerified': True, 'email': name + '@example.test', 'firstName': name, 'lastName': 'Test',
            'credentials': [{'type': 'password', 'value': 'isolated-password-12345', 'temporary': False}]}, expected={201})
        _, users = admin._request('GET', '/admin/realms/rokorag/users?username=' + name + '&exact=true', expected={200})
        accounts[name] = users[0]['id']
        if assigned:
            admin._request('POST', '/admin/realms/rokorag/users/' + accounts[name] + '/role-mappings/realm',
                           [roles[r] for r in assigned], expected={204})
    # Exercise SSO into Keycloak's actual console client, then its protected APIs.
    for name in accounts:
        with httpx.Client(timeout=15) as browser:
            browser_login(browser, base, name)
            token = browser_login(browser, base, admin_console=True)
            headers = {'Authorization': 'Bearer ' + token}
            permitted = name in {'both', 'identity'}
            assert browser.get(base + '/admin/realms/rokorag/users', headers=headers).status_code == (200 if permitted else 403)
            for realm in ('master', 'unrelated'):
                assert browser.get(base + '/admin/realms/' + realm + '/users', headers=headers).status_code in (401, 403)
            if name == 'both':
                response = browser.post(base + '/admin/realms/rokorag/users', headers=headers,
                                        json={'username': 'reversible', 'enabled': False})
                assert response.status_code == 201
                assert browser.delete(response.headers['location'], headers=headers).status_code == 204
            if name == 'identity':
                admin._request('DELETE', '/admin/realms/rokorag/users/' + accounts[name] + '/role-mappings/realm',
                               [roles[IDENTITY_ADMIN_ROLE]], expected={204})
                # Keycloak's console uses lightweight tokens: permission removal
                # must be checked on the server, even with the already-issued token.
                assert browser.get(base + '/admin/realms/rokorag/users', headers=headers).status_code == 403
                refreshed = browser_login(browser, base, admin_console=True)
                assert browser.get(base + '/admin/realms/rokorag/users', headers={'Authorization': 'Bearer ' + refreshed}).status_code == 403
                admin._request('POST', '/admin/realms/rokorag/users/' + accounts[name] + '/logout', expected={204})
                assert browser.get(base + '/admin/realms/rokorag/users', headers=headers).status_code in (401, 403)

    migrations = Path(__file__).parents[1] / 'deployment/sql/migrations/admin'
    with psycopg.connect(dsn, autocommit=True) as connection:
        for migration in ADMIN_MIGRATIONS:
            connection.execute((migrations / migration).read_text().split('-- migrate:down')[0])
        # Simulate an already installed system: no recorded original administrator.
        connection.execute("INSERT INTO admin.identity_bootstrap(singleton,status,identity_mode,completed_at) VALUES(true,'complete','local',now())")
    repository = IdentityBootstrapRepository(dsn)
    service = IdentityBootstrapService(repository, admin, environment='development',
        console_public_url='http://localhost:9999', console_client_secret='isolated-client-secret')
    assert provision(service, 'status')['status'] == 'identity_admin_selection_required'
    assert provision(service, 'select-identity-administrator', {'username': 'ordinary'})['account']['id'] == accounts['ordinary']
    assert provision(service, 'select-identity-administrator', {'username': 'rag'})['account']['id'] == accounts['rag']
    # Lose the response after the real grant; selection must survive a retry.
    real_grant = admin.grant_identity_administrator
    def interrupted(subject):
        real_grant(subject)
        raise IdentityBootstrapError('Simulated interrupted setup')
    with patch.object(admin, 'grant_identity_administrator', side_effect=interrupted):
        with pytest.raises(IdentityBootstrapError, match='interrupted'):
            provision(service, 'grant-identity-administrator', {'subject': accounts['rag']})
    assert repository.get().initial_identity_subject == accounts['rag']
    assert repository.get().identity_admin_granted_at is None
    assert provision(service, 'status')['status'] == 'complete'
    admin._request('DELETE', '/admin/realms/rokorag/users/' + accounts['rag'] + '/role-mappings/realm',
                   [roles[IDENTITY_ADMIN_ROLE]], expected={204})
    assert provision(service, 'status')['status'] == 'complete'
    _, actual = admin._request('GET', '/admin/realms/rokorag/users/' + accounts['rag'] + '/role-mappings/realm', expected={200})
    assert IDENTITY_ADMIN_ROLE not in {r['name'] for r in actual}
    # Fresh setup grants both roles, retaining OTP enrollment and temporary password.
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute('DELETE FROM admin.identity_bootstrap')
    state = service.configure_local(LocalIdentityInput('initial', 'initial@example.test', 'temporary-password-12345'))
    assert state.initial_identity_subject and state.identity_admin_granted_at
    _, initial = admin._request('GET', '/admin/realms/rokorag/users/' + state.initial_identity_subject, expected={200})
    assert 'CONFIGURE_TOTP' in initial['requiredActions']
    assert repository.install_password_pending()
    admin._request('PUT', '/admin/realms/rokorag/users/' + state.initial_identity_subject + '/reset-password',
                   {'type': 'password', 'value': 'replacement-password-12345', 'temporary': False}, expected={204})
    assert not repository.install_password_pending()
    repository.save(status='failed', identity_mode='local', last_error='Simulated lost setup response')
    assert provision(service, 'status')['status'] == 'awaiting_login_verification'
    # Enterprise completion chooses one verified account, not its entire group.
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute('DELETE FROM admin.identity_bootstrap')
    repository.save(status='awaiting_login_verification', identity_mode='enterprise_oidc',
        issuer_url='https://enterprise.example.test', provider_alias='enterprise',
        administrator_claim='groups', administrator_claim_value='rag-admins')
    state = service.complete_after_verified_administrator(accounts['rag'])
    # Console records the selection only; the host maintenance job performs the grant.
    assert state.initial_identity_subject == accounts['rag'] and not state.identity_admin_granted_at
    assert grant_pending_identity_administrator(service, admin)
    assert service.get_state().identity_admin_granted_at
    # Repeating completion is idempotent, and a different account never re-points it.
    assert service.complete_after_verified_administrator(accounts['rag']).initial_identity_subject == accounts['rag']
    with pytest.raises(IdentityBootstrapError, match='selected initial administrator'):
        service.complete_after_verified_administrator(accounts['both'])
    # The grant invalidates cached permissions; it never invents token claims.
    import time
    sessions = OidcSessionRepository(dsn)
    token, _ = sessions.create_session(Principal(accounts['rag'], 'rag', None, frozenset({PIPELINE_ADMIN_ROLE}),
                                                base + '/realms/rokorag', str(uuid4())), 'test-refresh', time.time()+60)
    sessions.record_initial_identity_grant(token, accounts['both'])
    with psycopg.connect(dsn) as connection:
        assert connection.execute('SELECT authorization_expires_at > now() FROM admin.console_sessions').fetchone()[0]
    sessions.record_initial_identity_grant(token, accounts['rag'])
    with psycopg.connect(dsn) as connection:
        assert not connection.execute('SELECT authorization_expires_at > now() FROM admin.console_sessions').fetchone()[0]
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT count(*) FROM keycloak.admin_event_entity WHERE resource_path LIKE '%role-mappings/realm%'").fetchone()[0] > 0


def test_live_session_refresh_role_removal_and_disable(live_keycloak):
    """
    GIVEN the identity administration case configured with admin.
    WHEN connection.execute() runs.
    THEN the expected value is truthy and
      auth.authenticate(token).is_pipeline_administrator is truthy.
    """
    import time
    from concurrent.futures import ThreadPoolExecutor
    from console.services.oidc_auth_service import OidcAuthService, OidcUnavailableError
    from shared.permissions import PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE
    base, dsn, _, _ = live_keycloak
    admin = KeycloakAdminClient(base, 'test-admin', 'isolated-test-only')
    admin.provision_base_realm('http://localhost:9999', 'isolated-client-secret')
    admin._request('PUT', '/admin/realms/rokorag', {'sslRequired': 'none'}, expected={204})
    admin._request('POST', '/admin/realms/rokorag/users', {'username': 'refresh-user', 'enabled': True,
        'emailVerified': True, 'email': 'refresh@example.test', 'firstName': 'Refresh', 'lastName': 'Test',
        'credentials': [{'type': 'password', 'value': 'isolated-password-12345', 'temporary': False}]}, expected={201})
    _, users = admin._request('GET', '/admin/realms/rokorag/users?username=refresh-user&exact=true', expected={200})
    subject = users[0]['id']
    admin.grant_identity_administrator(subject)
    migrations = Path(__file__).parents[1] / 'deployment/sql/migrations/admin'
    with psycopg.connect(dsn, autocommit=True) as connection:
        for migration in ADMIN_MIGRATIONS:
            connection.execute((migrations / migration).read_text().split('-- migrate:down')[0])
    repository = OidcSessionRepository(dsn)
    auth = OidcAuthService(repository, keycloak_internal_url=base, keycloak_public_url=base,
                           console_public_url='http://localhost:9999', client_secret='isolated-client-secret')
    with httpx.Client(timeout=15) as browser:
        login = browser_login(browser, base, 'refresh-user', auth_service=auth)
    token = login.session_token
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT authorization_expires_at <= now()+interval '60 seconds' FROM admin.console_sessions").fetchone()[0]
    assert auth.authenticate(token).is_pipeline_administrator
    _, role = admin._request('GET', '/admin/realms/rokorag/roles/' + PIPELINE_ADMIN_ROLE, expected={200})
    admin._request('DELETE', '/admin/realms/rokorag/users/' + subject + '/role-mappings/realm', [role], expected={204})
    def expire():
        with psycopg.connect(dsn) as connection:
            connection.execute('UPDATE admin.console_sessions SET authorization_expires_at=now()')
    expire()
    real_refresh = auth._refresh
    failures = []
    def checked_refresh(value):
        try:
            return real_refresh(value)
        except Exception as error:
            failures.append((type(error).__name__, str(error)))
            raise
    auth._refresh = checked_refresh
    with ThreadPoolExecutor(max_workers=4) as pool:
        principals = list(pool.map(auth.authenticate, [token]*4))
    assert all(p is not None and not p.is_pipeline_administrator and p.is_indexing_administrator for p in principals), (failures, [sorted(p.roles) if p else None for p in principals])
    expire()
    with patch.object(auth, '_post_form', side_effect=OidcUnavailableError('offline')):
        with pytest.raises(OidcUnavailableError):
            auth.authenticate(token)
    assert auth.authenticate(token) is not None
    admin._request('PUT', '/admin/realms/rokorag/users/' + subject, {'enabled': False}, expected={204})
    expire()
    assert auth.authenticate(token) is None
    assert auth.authenticate(token) is None
def test_live_maintenance_credential_scope_and_local_policy(live_keycloak):
    """
    GIVEN the identity administration case configured with provisioner.
    WHEN execution.get() runs.
    THEN granted equals set() and granted & set(WITHHELD) is false or empty.

    Host credential scope and realm policy, verified against the packaged Keycloak.
    """
    import secrets
    from urllib.parse import quote
    from console.services.identity_maintenance import (HARDENING_VERSION, PERMISSIONS, WITHHELD,
                                                       configure_policy, configure_realm_hardening,
                                                       create_client, effective_roles,
                                                       management_clients, verify_scope)
    base, dsn, _, _ = live_keycloak
    provisioner = KeycloakAdminClient(base, 'test-admin', 'isolated-test-only')
    provisioner.provision_base_realm('http://localhost:9999', 'isolated-client-secret')
    for realm in ('rokorag', 'master'):
        provisioner._request('PUT', '/admin/realms/' + realm, {'sslRequired': 'none'}, expected={204})
    provisioner.configure_advanced_administration('http://localhost:9999/identity', backchannel_url=base)

    credential = {'client_id': 'rokorag-host-maintenance-' + uuid4().hex,
                  'client_secret': 'isolated-' + secrets.token_urlsafe(32)}
    create_client(provisioner, credential)
    machine = KeycloakAdminClient(base, '', '', **credential)

    _, found = machine._request('GET', '/admin/realms/master/clients?clientId=' +
                                quote(credential['client_id'], safe=''), expected={200})
    _, account = machine._request('GET', '/admin/realms/master/clients/' + found[0]['id'] +
                                  '/service-account-user', expected={200})
    for realm, client_id in management_clients(machine).items():
        granted = effective_roles(machine, account['id'], client_id)
        assert granted == set(PERMISSIONS), realm
        assert not granted & set(WITHHELD), realm
    verify_scope(machine)  # Realm creation and self-impersonation must be refused.

    # A stricter operator policy is preserved rather than weakened.
    machine._request('PUT', '/admin/realms/rokorag', {'passwordPolicy': 'length(18)'}, expected={204})
    configure_policy(machine, require_totp=True)
    configure_policy(machine, require_totp=True)  # The migration runs once.
    for realm, expected in (('rokorag', 'length(18)'), ('master', 'length(14)')):
        _, data = machine._request('GET', '/admin/realms/' + realm, expected={200})
        assert expected in data['passwordPolicy'], (realm, data['passwordPolicy'])
        assert data['browserFlow'] == 'rokorag-local-mfa', realm
    _, executions = machine._request('GET', '/admin/realms/rokorag/authentication/flows/'
                                     'rokorag-local-mfa/executions', expected={200})
    otp = [e for e in executions if e.get('providerId') == 'auth-otp-form']
    assert len(otp) == 1 and otp[0]['requirement'] == 'REQUIRED'
    # Keycloak refuses to run a browser flow that demands a second factor before the
    # password branch: every sign-in then fails with HTTP 400 and no login page.
    # Making the conditional 2FA subflow REQUIRED reorders it to the front, so the
    # applied flow must be checked for order, not just for requirements.
    kinds = [e.get('providerId') for e in executions]
    assert 'auth-username-password-form' in kinds, kinds
    assert kinds.index('auth-username-password-form') < kinds.index('auth-otp-form'), kinds
    password = next(e for e in executions if e.get('providerId') == 'auth-username-password-form')
    assert password['requirement'] == 'REQUIRED'
    parent = [e for e in executions[:executions.index(otp[0])]
              if e.get('authenticationFlow')
              and e.get('level', 0) == otp[0].get('level', 0) - 1][-1]
    assert parent['requirement'] == 'REQUIRED', parent
    # Conditions inside the second-factor branch must not be able to bypass TOTP.
    for execution in executions[executions.index(parent) + 1:]:
        if execution.get('level', 0) <= parent.get('level', 0):
            break
        if execution['id'] != otp[0]['id']:
            assert execution['requirement'] == 'DISABLED', execution

    # Brute force and explicit session limits, applied once and verified.
    assert configure_realm_hardening(machine) == ['rokorag', 'master']
    assert configure_realm_hardening(machine) == []
    for realm in ('rokorag', 'master'):
        _, data = machine._request('GET', '/admin/realms/' + realm, expected={200})
        assert data['bruteForceProtected'] is True and data['permanentLockout'] is False
        assert data['failureFactor'] == 10 and data['maxFailureWaitSeconds'] == 3600
        assert data['ssoSessionIdleTimeout'] == 1800 and data['ssoSessionMaxLifespan'] == 43200
        assert data['ssoSessionIdleTimeoutRememberMe'] == 1800
        assert data['attributes']['rokorag.realm-hardening-version'] == HARDENING_VERSION

    # Keycloak itself enforces the length, not only the installer prompt.
    machine._request('POST', '/admin/realms/rokorag/users', {'username': 'policy-probe', 'enabled': True,
                         'email': 'policy@example.test', 'emailVerified': True}, expected={201})
    _, users = machine._request('GET', '/admin/realms/rokorag/users?username=policy-probe&exact=true',
                                expected={200})
    target = users[0]['id']
    for value, expected in (('seventeen-chars-1', 400), ('eighteen-chars-123', 204)):
        status, _ = machine._request('PUT', '/admin/realms/rokorag/users/' + target + '/reset-password',
                                     {'type': 'password', 'value': value, 'temporary': False},
                                     expected={200, 204, 400})
        assert status == expected, (value, status)
    machine._request('POST', '/admin/realms/master/users', {'username': 'policy-master-probe',
                         'enabled': True, 'email': 'policy-master@example.test', 'emailVerified': True},
                     expected={201})
    _, users = machine._request('GET', '/admin/realms/master/users?username=policy-master-probe&exact=true',
                                expected={200})
    assert users, 'master probe user was not created'
    for value, expected in (('thirteen-char', 400), ('fourteen-chars', 204)):
        status, _ = machine._request('PUT', '/admin/realms/master/users/' + users[0]['id'] + '/reset-password',
                                     {'type': 'password', 'value': value, 'temporary': False},
                                     expected={200, 204, 400})
        assert status == expected, (value, status)


def retirement_setup(live_keycloak, monkeypatch, operational_username):
    """Real Keycloak + PostgreSQL state for one retirement attempt."""
    import time
    from console.services import identity_maintenance as host_identity
    base, dsn, _, _ = live_keycloak
    admin = KeycloakAdminClient(base, 'test-admin', 'isolated-test-only')
    admin.provision_base_realm('http://localhost:9999', 'isolated-client-secret')
    for realm in ('rokorag', 'master'):
        admin._request('PUT', '/admin/realms/' + realm, {'sslRequired': 'none'}, expected={204})
    admin.configure_advanced_administration('http://localhost:9999/identity', backchannel_url=base)
    # The retire action runs as the host maintenance credential, exactly as in production.
    import secrets
    from console.services.identity_maintenance import create_client
    credential = {'client_id': 'rokorag-host-maintenance-' + uuid4().hex,
                  'client_secret': 'isolated-' + secrets.token_urlsafe(32)}
    create_client(admin, credential)
    migrations = Path(__file__).parents[1] / 'deployment/sql/migrations/admin'
    # The selected human administrator must be a real, enabled realm account.
    admin._request('POST', '/admin/realms/rokorag/users', {'username': 'retire-human', 'enabled': True,
                         'email': 'retire@example.test', 'emailVerified': True}, expected={201})
    _, humans = admin._request('GET', '/admin/realms/rokorag/users?username=retire-human&exact=true',
                               expected={200})
    subject = humans[0]['id']
    with psycopg.connect(dsn, autocommit=True) as connection:
        for migration in ADMIN_MIGRATIONS:
            connection.execute((migrations / migration).read_text().split('-- migrate:down')[0])
        connection.execute("INSERT INTO admin.identity_bootstrap(singleton,status,identity_mode,completed_at,"
                           "issuer_url,provider_alias,administrator_claim,administrator_claim_value,"
                           "initial_identity_subject,identity_admin_granted_at) "
                           "VALUES(true,'complete','enterprise_oidc',now(),'https://enterprise.example.test',"
                           "'enterprise','groups','rag-admins',%s,now())", (subject,))
        assert IdentityBootstrapRepository(dsn).get().initial_identity_subject == subject
    # A throwaway master account stands in for the installer bootstrap user.
    admin._request('POST', '/admin/realms/master/users', {'username': operational_username, 'enabled': True,
                         'email': operational_username + '@example.test', 'emailVerified': True,
                         'credentials': [{'type': 'password', 'value': 'operational-password-1',
                                          'temporary': False}]}, expected={201})
    _, found = admin._request('GET', '/admin/realms/master/users?username=' + operational_username +
                              '&exact=true', expected={200})
    for name, value in (('DATABASE_URL', dsn), ('KEYCLOAK_URL', base),
                        ('KEYCLOAK_PUBLIC_URL', 'http://localhost:9999/identity'),
                        ('CONSOLE_PUBLIC_URL', 'http://localhost:9999'),
                        ('OAUTH2_PROXY_PUBLIC_URL', 'http://localhost:9998'),
                        ('BIFROST_PUBLIC_URL', 'http://localhost:9997'),
                        ('CONSOLE_OIDC_CLIENT_SECRET', 'isolated-client-secret'),
                        ('ROKORAG_MAINTENANCE_CLIENT_ID', credential['client_id']),
                        ('ROKORAG_MAINTENANCE_CLIENT_SECRET', credential['client_secret'])):
        monkeypatch.setenv(name, value)
    values = {'bootstrap_id': found[0]['id'], 'not_before': time.time() - 60,
              'public_url': 'http://localhost:9999/identity'}
    return admin, dsn, subject, host_identity, values


def test_live_bootstrap_retirement_deletes_and_is_idempotent(live_keycloak, monkeypatch):
    """
    GIVEN the identity administration fixtures used by this case.
    WHEN host_identity.execute() runs.
    THEN live bootstrap retirement deletes and is idempotent.
    """
    admin, dsn, subject, host_identity, values = retirement_setup(live_keycloak, monkeypatch, 'lab-operational')
    admin.grant_identity_administrator(subject)
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute('INSERT INTO admin.identity_retirement_login(singleton,subject,verified_at) '
                           'VALUES(true,%s,now()) ON CONFLICT(singleton) DO UPDATE SET subject=excluded.subject',
                           (subject,))
    assert host_identity.execute('retire', values) == {'status': 'retired'}
    assert admin._request('GET', '/admin/realms/master/users/' + values['bootstrap_id'],
                          expected={200, 404})[0] == 404
    # The original password can no longer obtain tokens.
    denied = httpx.post(admin.base_url + '/realms/master/protocol/openid-connect/token',
                        data={'grant_type': 'password', 'client_id': 'admin-cli',
                              'username': 'lab-operational', 'password': 'operational-password-1'})
    assert denied.status_code in (400, 401)
    assert host_identity.execute('retire', values) == {'status': 'retired'}  # Safe to retry.


def test_live_policy_preserves_broker_branch_and_requires_local_totp(live_keycloak):
    """
    GIVEN the identity administration case configured with admin and before.
    WHEN configure_policy() runs.
    THEN live policy preserves broker branch and requires local totp.
    """
    base, dsn, _, _ = live_keycloak
    from console.services.identity_maintenance import configure_policy
    admin = KeycloakAdminClient(base, 'test-admin', 'isolated-test-only')
    admin.provision_base_realm('http://localhost:9999', 'isolated-client-secret')
    for realm in ('rokorag', 'master'):
        admin._request('PUT', '/admin/realms/' + realm, {'sslRequired': 'none'}, expected={204})
    before = admin._request('GET', '/admin/realms/rokorag/authentication/flows/browser/executions', expected={200})[1]
    configure_policy(admin)
    _, after = admin._request('GET', '/admin/realms/rokorag', expected={200})
    assert 'length(14)' in after['passwordPolicy']
    executions = admin._request('GET', '/admin/realms/rokorag/authentication/flows/' + after['browserFlow'] + '/executions', expected={200})[1]
    broker = lambda rows: next(e['requirement'] for e in rows if e.get('providerId') == 'identity-provider-redirector')
    assert broker(executions) == broker(before)
    assert next(e['requirement'] for e in executions if e.get('providerId') == 'auth-otp-form') == 'REQUIRED'

def test_live_policy_rerun_with_the_marker_present_keeps_sign_in_usable(live_keycloak):
    """
    GIVEN identity administration with the marker present keeps sign in usable.
    WHEN (realm.get('attributes') or {}).get() runs.
    THEN live policy rerun with the marker present keeps sign in usable.

    Re-running the migration on an already-migrated realm must not break sign-in.

    The realm carries the version marker, so configure_policy takes its skip path.
    That path still has to leave the browser flow executable: a flow that demands a
    second factor ahead of the username/password branch is refused outright by
    Keycloak, which is the HTTP 400 this regression produced.
    """
    import httpx
    from console.services.identity_maintenance import (POLICY_VERSION, configure_policy,
                                                       configure_realm_hardening)
    base, _, _, _ = live_keycloak
    admin = KeycloakAdminClient(base, 'test-admin', 'isolated-test-only')
    admin.provision_base_realm('http://localhost:9999', 'isolated-client-secret')
    for realm in ('rokorag', 'master'):
        admin._request('PUT', '/admin/realms/' + realm, {'sslRequired': 'none'}, expected={204})
    configure_policy(admin, require_totp=True)
    configure_realm_hardening(admin)

    path = '/admin/realms/rokorag'
    _, realm = admin._request('GET', path, expected={200})
    assert (realm.get('attributes') or {}).get('rokorag.local-policy-version') == POLICY_VERSION
    assert realm['browserFlow'] == 'rokorag-local-mfa'
    # An explicit operator choice on a migrated realm must survive the rerun.
    admin._request('PUT', path, {'passwordPolicy': 'length(20)'}, expected={204})

    def sign_in():
        return httpx.get(base + '/realms/rokorag/protocol/openid-connect/auth', params={
            'client_id': 'rokorag-console',
            'redirect_uri': 'http://localhost:9999/auth/callback',
            'response_type': 'code', 'scope': 'openid profile email', 'state': 'x'}, timeout=15)

    exec_path = path + '/authentication/flows/rokorag-local-mfa/executions'
    for attempt in range(3):
        configure_policy(admin, require_totp=True)   # marker present: the skip path
        _, executions = admin._request('GET', exec_path, expected={200})
        kinds = [e.get('providerId') for e in executions]
        assert kinds.index('auth-username-password-form') < kinds.index('auth-otp-form'), \
            (attempt, kinds)
        response = sign_in()
        assert response.status_code != 400 and 'kc-error-message' not in response.text, \
            (attempt, response.status_code)
    _, after = admin._request('GET', path, expected={200})
    assert after['passwordPolicy'] == 'length(20)'  # not re-written by the rerun


def test_live_retirement_is_blocked_before_the_administrator_is_verified(live_keycloak, monkeypatch):
    """
    GIVEN the identity administration fixtures used by this case.
    WHEN host_identity.execute() runs.
    THEN live retirement is blocked before the administrator is verified.
    """
    admin, dsn, subject, host_identity, values = retirement_setup(
        live_keycloak, monkeypatch, 'lab-operational-blocked')
    # No fresh verified sign-in yet, and the selected account lacks the Identity role.
    assert host_identity.execute('retire', values) == {'status': 'pending'}
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute('INSERT INTO admin.identity_retirement_login(singleton,subject,verified_at) '
                           'VALUES(true,%s,now()) ON CONFLICT(singleton) DO UPDATE SET subject=excluded.subject',
                           (subject,))
    # A verified sign-in alone is not enough without the Identity administrator role.
    assert host_identity.execute('retire', values) == {'status': 'pending'}
    assert admin._request('GET', '/admin/realms/master/users/' + values['bootstrap_id'],
                          expected={200, 404})[0] == 200
