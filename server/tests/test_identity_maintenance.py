"""Credential isolation and interrupted identity lifecycle regressions."""
import json
import time
from unittest.mock import Mock
import pytest

from scripts.deployment import identity_maintenance as host
from console.services import identity_maintenance as maintenance
from console.services.identity_bootstrap_service import KeycloakAdminClient, IdentityBootstrapError
from console.services.identity_maintenance import KEYCLOAK_DEFAULTS


def test_console_without_machine_credentials_fails_closed():
    """
    GIVEN the identity maintenance case configured with admin.
    WHEN pytest.raises() runs.
    THEN console without machine credentials fails closed.
    """
    admin = KeycloakAdminClient('http://keycloak:8080', '', '')
    with pytest.raises(IdentityBootstrapError, match='deployment host'):
        admin._token()


def test_service_token_uses_client_credentials_without_human_password():
    """
    GIVEN the identity maintenance case configured with admin.
    WHEN admin._token() runs.
    THEN service token uses client credentials without human password.
    """
    admin = KeycloakAdminClient('http://keycloak:8080', 'unused', 'unused',
                               client_id='service', client_secret='synthetic-secret')
    admin._open_json = Mock(return_value={'access_token': 'token', 'expires_in': 60})
    assert admin._token() == 'token'
    request = admin._open_json.call_args.args[0]
    assert b'grant_type=client_credentials' in request.data
    assert b'username' not in request.data
    assert b'password' not in request.data


def test_job_keeps_admin_secret_out_of_service_spec_and_console(monkeypatch):
    """
    GIVEN the identity maintenance case configured with calls and spec.
    WHEN str() runs.
    THEN job keeps admin secret out of service spec and console.
    """
    calls = []
    spec = {'Spec': {'TaskTemplate': {'ContainerSpec': {'Image': 'app@sha256:test',
        'Env': ['KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME=old', 'ROKORAG_SECRET_ENV=' + json.dumps({
            'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD': '@@SECRET:KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD@@',
            'DATABASE_URL': 'postgres://@@SECRET:POSTGRES_PASSWORD@@'})],
        'Secrets': [{'SecretName': 'db-password', 'File': {'Name': 'POSTGRES_PASSWORD', 'UID': '0', 'GID': '0', 'Mode': 256}},
                    {'SecretName': 'old-bootstrap', 'File': {'Name': 'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD', 'UID': '0', 'GID': '0', 'Mode': 256}}]},
        'Networks': [{'Target': 'internal'}]}}}
    def run(*args, **kwargs):
        calls.append((args, kwargs))
        if args[:2] == ('service', 'inspect'):
            return json.dumps([spec])
        if args[0] == 'info':
            return 'node-id'
        if args[0] == 'ps':
            return 'isolated-job-container'
        if args[0] == 'exec':
            return '{"status":"ok"}'
        return ''
    docker = Mock(run=run)
    host.job(docker, {'stack': 'test'}, 'verify', credential={'client_id': 'service', 'client_secret': 'synthetic-private'})
    creation = next(args for args, _ in calls if args[:2] == ('service', 'create'))
    assert 'synthetic-private' not in str(creation)
    assert 'old-bootstrap' not in str(creation)
    assert 'KEYCLOAK_BOOTSTRAP' not in str(creation)
    invocation, options = next(c for c in calls if c[0][0] == 'exec')
    assert invocation[2] == 'isolated-job-container'
    assert 'synthetic-private' not in str(invocation)
    assert json.loads(options['input'])['credential']['client_secret'] == 'synthetic-private'
    assert calls[-1][0][:2] == ('service', 'rm')


def test_failed_replacement_verification_keeps_old_credential_and_resumes(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance case configured with old and state.
    WHEN pytest.raises() runs.
    THEN failed replacement verification keeps old credential and resumes.
    """
    old = {'client_id': 'old', 'client_secret': 'old-secret', 'created_at': 0}
    state = {'active': old}
    calls = []
    fail = True
    def job(docker, config, action, values=None, credential=None, **kwargs):
        calls.append((action, values, credential))
        if action == 'verify' and fail:
            raise ValueError('replacement not usable')
        return {'status': 'ok'}
    monkeypatch.setattr(host, 'job', job)
    with pytest.raises(ValueError, match='not usable'):
        host.rotate(None, {}, tmp_path, state)
    persisted = host.read(tmp_path)
    assert persisted['active'] == old
    pending = persisted['pending']
    assert not any(action == 'delete-client' for action, _, _ in calls)
    fail = False
    host.rotate(None, {}, tmp_path, persisted)
    assert host.read(tmp_path)['active'] == pending
    assert 'retiring' not in host.read(tmp_path)
    assert calls[-1] == ('delete-client', {'client_id': 'old'}, pending)


def test_interrupted_old_generation_cleanup_keeps_new_active(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance case configured with state.
    WHEN pytest.raises() runs.
    THEN interrupted old generation cleanup keeps new active.
    """
    state = {'active': {'client_id': 'old', 'client_secret': 'old-secret', 'created_at': 0}}
    def job(docker, config, action, *args, **kwargs):
        if action == 'delete-client':
            raise ValueError('cleanup interrupted')
        return {'status': 'ok'}
    monkeypatch.setattr(host, 'job', job)
    with pytest.raises(ValueError, match='cleanup interrupted'):
        host.rotate(None, {}, tmp_path, state)
    persisted = host.read(tmp_path)
    assert persisted['active']['client_id'] != 'old'
    assert persisted['retiring'] == 'old'
    monkeypatch.setattr(host, 'job', Mock(return_value={'status': 'ok'}))
    host.cleanup_generation(None, {}, tmp_path, persisted)
    assert 'retiring' not in host.read(tmp_path)


def test_retirement_pending_does_not_touch_live_services(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance case configured with docker.
    WHEN host.read(tmp_path).get() runs.
    THEN retirement pending does not touch live services.
    """
    from contextlib import contextmanager
    @contextmanager
    def locked(config):
        yield tmp_path
    monkeypatch.setattr(host, 'locked', locked)
    monkeypatch.setattr(host, 'job', Mock(return_value={'status': 'pending'}))
    host.save(tmp_path, {'active': {'client_id': 'machine'}, 'bootstrap_id': 'exact-id', 'not_before': 10})
    docker = Mock()
    host.retire(docker, {})
    docker.run.assert_not_called()
    assert not host.read(tmp_path).get('account_deleted')


def test_host_status_never_prints_credentials(monkeypatch, tmp_path, capsys):
    """
    GIVEN the identity maintenance fixtures used by this case.
    WHEN capsys.readouterr() runs.
    THEN 'generation' appears in output and 'synthetic-private' is absent from output.
    """
    from contextlib import contextmanager
    @contextmanager
    def locked(config):
        yield tmp_path
    monkeypatch.setattr(host, 'locked', locked)
    host.save(tmp_path, {'active': {'client_id': 'generation', 'client_secret': 'synthetic-private', 'created_at': 0}})
    host.command(None, {}, 'status')
    output = capsys.readouterr().out
    assert 'generation' in output
    assert 'synthetic-private' not in output


def test_job_reports_the_failed_stage_instead_of_a_generic_error(monkeypatch):
    """
    GIVEN the identity maintenance case configured with spec.
    WHEN pytest.raises() runs.
    THEN job reports the failed stage instead of a generic error.
    """
    spec = {'Spec': {'TaskTemplate': {'ContainerSpec': {'Image': 'app@sha256:test', 'Env': [], 'Secrets': []},
                                      'Networks': []}}}
    def run(*args, **kwargs):
        if args[:2] == ('service', 'inspect'):
            return json.dumps([spec])
        if args[0] == 'info':
            return 'node-id'
        if args[0] == 'ps':
            return 'job-container'
        if args[0] == 'exec':
            return json.dumps({'status': 'error', 'stage': 'client_configuration'})
        return ''
    monkeypatch.setattr(host, 'write', lambda *args, **kwargs: None)
    with pytest.raises(host.MaintenanceError) as failure:
        host.job(type('D', (), {'run': staticmethod(run)})(), {'stack': 'test'}, 'ingress')
    assert failure.value.stage == 'client_configuration'
    assert 'client_configuration' in str(failure.value)


def test_revoke_removes_every_credential_generation(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance case configured with deleted.
    WHEN any() runs.
    THEN revoke removes every credential generation.
    """
    from contextlib import contextmanager
    @contextmanager
    def locked(config):
        yield tmp_path
    monkeypatch.setattr(host, 'locked', locked)
    deleted = []
    def authenticated_delete(docker, config, action, values=None, credential=None, **kwargs):
        assert credential['client_id'] == 'new'
        assert credential['client_secret'] == 'a'
        deleted.append(values['client_id'])
        return {'status': 'ok'}
    monkeypatch.setattr(host, 'job', authenticated_delete)
    monkeypatch.setattr(host, 'stop_timer', lambda name: None)
    monkeypatch.setattr(host, 'audit', lambda *args, **kwargs: None)
    host.save(tmp_path, {
        'active': {'client_id': 'new', 'client_secret': 'a', 'created_at': 0},
        'pending': {'client_id': 'replacement', 'client_secret': 'b', 'created_at': 0},
        'retiring': 'old'})
    host.command(None, {'stack': 'test'}, 'revoke')
    assert sorted(deleted) == ['new', 'old', 'replacement']
    assert deleted == ['old', 'replacement', 'new']
    persisted = host.read(tmp_path)
    assert not any(key in persisted for key in ('active', 'pending', 'retiring'))
    assert persisted['revoked'] is True


def test_timer_units_are_fixed_and_reject_injection():
    """
    GIVEN the identity maintenance fixtures used by this case.
    WHEN host.timer_units() runs.
    THEN timer units are fixed and reject injection.
    """
    units = host.timer_units('/opt/rokorag/runtime/.venv/bin/python',
                             '/opt/rokorag/current/scripts/deploy.py',
                             '/var/lib/rokorag/installations/prod/settings.json')
    service = units['.service']
    assert 'NoNewPrivileges=true' in service and 'PrivateTmp=true' in service and 'UMask=0077' in service
    assert '--retire-pending' in service
    assert 'KEYCLOAK' not in service and 'PASSWORD' not in service.upper()
    assert 'OnUnitInactiveSec=30' in units['.timer']
    for hostile in ('/opt/rokorag/x"; rm -rf /', '/opt/rokorag/back\\slash'):
        with pytest.raises(ValueError, match='Unsupported systemd command path'):
            host.timer_units(hostile, '/opt/rokorag/scripts/deploy.py', '/var/lib/rokorag/settings.json')


def test_timer_is_not_rearmed_when_units_are_unchanged(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance scenario where units are unchanged.
    WHEN host.install_timer() runs.
    THEN timer is not rearmed when units are unchanged.
    """
    calls, written = [], {}
    fixed = {'.service': 'unit-text', '.timer': 'timer-text'}
    monkeypatch.setattr(host, 'directory', lambda config: tmp_path)
    monkeypatch.setattr(host, 'UNIT_DIRECTORY', tmp_path)
    monkeypatch.setattr(host, 'timer_units', lambda *args: dict(fixed))
    monkeypatch.setattr(host, 'verify_unit', lambda name, text: None)
    monkeypatch.setattr(host.os, 'geteuid', lambda: 0, raising=False)
    monkeypatch.setattr(host.sys, 'platform', 'linux')

    def record(path, content, mode=0o600):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        written[path.name] = content
    monkeypatch.setattr(host, 'write', record)
    from subprocess import CompletedProcess
    enabled = False

    def systemctl(command, **kwargs):
        nonlocal enabled
        calls.append(command)
        if command[1] == 'enable':
            enabled = True
        return CompletedProcess(command, int(command[1] == 'is-enabled' and not enabled))

    monkeypatch.setattr(host.subprocess, 'run', systemctl)

    host.install_timer({'stack': 'test'}, tmp_path / 'settings.json')
    assert ['systemctl', 'enable', '--now', 'rokorag-test-identity-retirement.timer'] in calls

    calls.clear()
    host.install_timer({'stack': 'test'}, tmp_path / 'settings.json')
    assert [call[1] for call in calls] == ['is-enabled', 'is-active']
    enabled = False
    calls.clear()
    host.install_timer({'stack': 'test'}, tmp_path / 'settings.json')
    assert [call[1] for call in calls] == ['is-enabled', 'daemon-reload', 'enable']


@pytest.mark.parametrize('load_state', ['loaded', 'not-found'])
def test_timer_cleanup_is_idempotent(monkeypatch, tmp_path, load_state):
    """
    GIVEN identity maintenance with the supplied load state cases.
    WHEN host.stop_timer() runs.
    THEN timer cleanup is idempotent.
    """
    from subprocess import CompletedProcess
    calls = []

    def systemctl(command, **kwargs):
        calls.append(command[1])
        return CompletedProcess(command, 0, load_state + '\n')

    monkeypatch.setattr(host, 'UNIT_DIRECTORY', tmp_path)
    monkeypatch.setattr(host.subprocess, 'run', systemctl)
    (tmp_path / 'test.service').touch()
    host.stop_timer('test')
    assert calls == (['show', 'disable', 'daemon-reload'] if load_state == 'loaded'
                     else ['show', 'daemon-reload'])
    calls.clear()
    load_state = 'not-found'
    host.stop_timer('test')
    assert calls == ['show']


def test_timer_cleanup_preserves_units_on_systemd_failure(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance case configured with timer.
    WHEN host.stop_timer() runs.
    THEN timer cleanup preserves units on systemd failure.
    """
    from subprocess import CalledProcessError, CompletedProcess

    def systemctl(command, **kwargs):
        if command[1] == 'disable':
            assert kwargs['check']
            raise CalledProcessError(1, command)
        return CompletedProcess(command, 0, 'loaded\n')

    monkeypatch.setattr(host, 'UNIT_DIRECTORY', tmp_path)
    monkeypatch.setattr(host.subprocess, 'run', systemctl)
    timer = tmp_path / 'test.timer'
    timer.touch()
    with pytest.raises(CalledProcessError):
        host.stop_timer('test')
    assert timer.exists()


def test_timer_is_removed_once_retirement_or_revocation_finishes(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance case configured with stopped.
    WHEN host.install_timer() runs.
    THEN timer is removed once retirement or revocation finishes.
    """
    stopped = []
    monkeypatch.setattr(host, 'directory', lambda config: tmp_path)
    monkeypatch.setattr(host, 'stop_timer', lambda name: stopped.append(name))
    monkeypatch.setattr(host.os, 'geteuid', lambda: 0, raising=False)
    monkeypatch.setattr(host.sys, 'platform', 'linux')
    for state in ({'retired': True}, {'revoked': True}):
        host.save(tmp_path, state)
        host.install_timer({'stack': 'test'}, tmp_path / 'settings.json')
    assert stopped == ['rokorag-test-identity-retirement', 'rokorag-test-identity-retirement']


class RetirementClient:
    """Answers only the fixed calls the retire action makes."""

    def __init__(self, *, roles, required_actions=(), credentials=({'type': 'otp'},), bootstrap=True):
        self.roles, self.required_actions = roles, list(required_actions)
        self.credentials, self.bootstrap = list(credentials), bootstrap
        self.writes, self.reads, self.broker_url = [], 0, None

    def identity_administrator_candidate(self, *, subject=None, username=None):
        if not subject:
            raise IdentityBootstrapError('Select one existing RokoRAG administrator account.')
        return {'id': subject, 'username': 'human', 'email': 'human@example.test'}

    def configure_advanced_administration(self, url):
        self.broker_url = url

    def _request(self, method, path, body=None, expected=None):
        if path.endswith('/role-mappings/realm/composite'):
            return 200, [{'name': name} for name in self.roles]
        if path.endswith('/credentials'):
            return 200, self.credentials
        if path.startswith('/admin/realms/master/users/'):
            if method == 'GET':
                self.reads += 1
                return (200, {}) if self.bootstrap and self.reads == 1 else (404, None)
            self.writes.append((method, path.rsplit('/', 1)[-1]))
            return 204, None
        if path.startswith('/admin/realms/rokorag/users/'):
            return 200, {'id': path.rsplit('/', 1)[-1], 'enabled': True,
                         'requiredActions': self.required_actions}
        raise AssertionError('Unexpected admin call: ' + method + ' ' + path)


def retirement_environment(monkeypatch, client, state, login_row):
    service = type('Service', (), {
        'keycloak': client,
        'get_state': lambda self: state,
        'repository': type('R', (), {'grant_initial_identity_administrator': lambda self, *a: None})(),
    })()
    monkeypatch.setattr(maintenance.IdentityBootstrapService, 'from_environment', classmethod(
        lambda cls: service))
    monkeypatch.setattr(maintenance, 'last_verified_login', lambda: login_row)
    return service


def identity_state(**overrides):
    from console.services.identity_bootstrap_service import IdentityBootstrapState
    values = dict(status='complete', identity_mode='local', initial_identity_subject='human-1',
                  identity_admin_granted_at=None, identity_admin_auto_assign=True)
    return IdentityBootstrapState(**{**values, **overrides})


@pytest.mark.parametrize('case', ['ordinary-user', 'wrong-administrator', 'stale-login',
                                  'missing-identity-role', 'incomplete-mfa', 'no-authenticator'])
def test_retirement_is_refused_until_the_administrator_is_genuinely_verified(monkeypatch, case):
    """
    GIVEN identity maintenance with the supplied case cases.
    WHEN maintenance.execute() runs.
    THEN retirement is refused until the administrator is genuinely verified.
    """
    from datetime import datetime, timezone
    from console.services.identity_bootstrap_service import IDENTITY_ADMIN_ROLE
    verified = datetime.fromtimestamp(100, timezone.utc)
    client = RetirementClient(roles=[IDENTITY_ADMIN_ROLE, 'rokorag-pipeline-admin'])
    row, not_before, state = ('human-1', verified), 10, identity_state()
    if case == 'ordinary-user':
        state = identity_state(initial_identity_subject=None)
    elif case == 'wrong-administrator':
        row = ('someone-else', verified)
    elif case == 'stale-login':
        not_before = 10_000
    elif case == 'missing-identity-role':
        client = RetirementClient(roles=['rokorag-pipeline-admin'])
    elif case == 'incomplete-mfa':
        client = RetirementClient(roles=[IDENTITY_ADMIN_ROLE], required_actions=['CONFIGURE_TOTP'])
    elif case == 'no-authenticator':
        client = RetirementClient(roles=[IDENTITY_ADMIN_ROLE], credentials=[])
    retirement_environment(monkeypatch, client, state, row)
    result = maintenance.execute('retire', {'bootstrap_id': 'bootstrap-1', 'not_before': not_before,
                                           'public_url': 'https://identity.example.test'})
    assert result == {'status': 'pending'}
    assert client.writes == [] and client.broker_url is None


class HardeningClient:
    """Answers only the realm reads and writes the hardening migration performs."""

    def __init__(self, realms):
        self.realms = {name: dict(values) for name, values in realms.items()}
        self.writes = []

    def _request(self, method, path, body=None, expected=None):
        name = path.split('/')[3]
        if method == 'GET':
            return (200, dict(self.realms[name])) if name in self.realms else (404, None)
        self.writes.append((name, dict(body or {})))
        self.realms.setdefault(name, {}).update(body or {})
        return 204, None


def test_realm_hardening_sets_limits_once_and_keeps_explicit_choices():
    # master carries Keycloak's built-in defaults; rokorag carries an explicit
    # operator choice that must survive in either direction.
    """
    GIVEN the identity maintenance case configured with realms and client.
    WHEN maintenance.configure_realm_hardening() runs.
    THEN realm hardening sets limits once and keeps explicit choices.
    """
    realms = {'rokorag': {'ssoSessionMaxLifespan': 7200, 'failureFactor': 5},
              'master': dict(KEYCLOAK_DEFAULTS)}
    client = HardeningClient(realms)
    assert maintenance.configure_realm_hardening(client) == ['rokorag', 'master']
    for name in ('rokorag', 'master'):
        realm = client.realms[name]
        assert realm['bruteForceProtected'] is True and realm['permanentLockout'] is False
        assert realm['maxFailureWaitSeconds'] == 3600
        assert realm['ssoSessionIdleTimeoutRememberMe'] == realm['ssoSessionIdleTimeout']
        assert realm['attributes']['rokorag.realm-hardening-version'] == maintenance.HARDENING_VERSION
    # Keycloak's own defaults are not an administrator choice: they are replaced.
    assert client.realms['master']['failureFactor'] == 10
    assert client.realms['master']['ssoSessionMaxLifespan'] == 43200
    # An explicit operator value is preserved, whether stricter or looser.
    assert client.realms['rokorag']['failureFactor'] == 5
    assert client.realms['rokorag']['ssoSessionMaxLifespan'] == 7200

    # Already migrated: a later operator change is left alone on the next update.
    client.realms['rokorag']['ssoSessionIdleTimeout'] = 900
    client.writes.clear()
    assert maintenance.configure_realm_hardening(client) == []
    assert client.writes == [] and client.realms['rokorag']['ssoSessionIdleTimeout'] == 900


def test_realm_hardening_reports_a_value_keycloak_refused():
    """
    GIVEN the identity maintenance fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN realm hardening reports a value Keycloak refused.
    """
    class Refusing(HardeningClient):
        def _request(self, method, path, body=None, expected=None):
            result = super()._request(method, path, body, expected)
            if method == 'GET' and result[1].get('bruteForceProtected'):
                result[1]['bruteForceProtected'] = False
            return result

    with pytest.raises(IdentityBootstrapError, match='could not be verified'):
        maintenance.configure_realm_hardening(Refusing({'rokorag': {}, 'master': {}}))


def test_personal_client_origins_follow_connection_state(monkeypatch):
    """
    GIVEN the identity maintenance fixtures used by this case.
    WHEN maintenance.desired_personal_origins() runs.
    THEN origins equals the expected value and maintenance.desired_personal_origins()
      equals {'claude': 'https://claude.example.test'}.
    """
    monkeypatch.setenv('ROKORAG_DIRECT_ORIGIN', 'https://direct.example.test')
    rows = [{'provider': 'claude', 'enabled': True, 'runtime_ready': True,
             'public_origin': 'https://claude.example.test'},
            {'provider': 'openai', 'enabled': True, 'runtime_ready': False,
             'public_origin': 'https://chatgpt.example.test'},
            {'provider': 'openai', 'enabled': False, 'runtime_ready': True,
             'public_origin': 'https://chatgpt.example.test'}]
    origins = maintenance.desired_personal_origins(rows, {'enabled': True, 'ready': True})
    assert origins == {'claude': 'https://claude.example.test', 'direct': 'https://direct.example.test'}
    assert maintenance.desired_personal_origins(rows, {'enabled': False, 'ready': True}) == \
        {'claude': 'https://claude.example.test'}
def test_retirement_verifies_the_administrator_then_deletes_the_bootstrap_account(monkeypatch):
    """
    GIVEN the identity maintenance case configured with client.
    WHEN maintenance.execute() runs.
    THEN retirement verifies the administrator then deletes the bootstrap account.
    """
    from datetime import datetime, timezone
    from console.services.identity_bootstrap_service import IDENTITY_ADMIN_ROLE
    client = RetirementClient(roles=[IDENTITY_ADMIN_ROLE])
    retirement_environment(monkeypatch, client, identity_state(),
                           ('human-1', datetime.fromtimestamp(100, timezone.utc)))
    result = maintenance.execute('retire', {'bootstrap_id': 'bootstrap-1', 'not_before': 10,
                                           'public_url': 'https://identity.example.test'})
    assert result == {'status': 'retired'}
    assert client.broker_url == 'https://identity.example.test'
    assert [method for method, _ in client.writes] == ['PUT', 'POST', 'DELETE']
    assert client.reads == 2  # Confirms the account is gone before reporting success.


def test_retirement_requires_the_public_address_for_broker_verification(monkeypatch):
    """
    GIVEN the identity maintenance case configured with client.
    WHEN pytest.raises() runs.
    THEN retirement requires the public address for broker verification.
    """
    from datetime import datetime, timezone
    from console.services.identity_bootstrap_service import IDENTITY_ADMIN_ROLE
    client = RetirementClient(roles=[IDENTITY_ADMIN_ROLE])
    retirement_environment(monkeypatch, client, identity_state(),
                           ('human-1', datetime.fromtimestamp(100, timezone.utc)))
    with pytest.raises(IdentityBootstrapError, match='public sign-in address'):
        maintenance.execute('retire', {'bootstrap_id': 'bootstrap-1', 'not_before': 10, 'public_url': ''})


def test_console_personal_sign_in_never_calls_keycloak_administration(monkeypatch):
    """
    GIVEN the identity maintenance fixtures used by this case.
    WHEN personal_login.provisioned_personal_client() runs.
    THEN personal_login.provisioned_personal_client() equals 'rokorag-personal-claude'
      and personal_login.PersonalRoutingError is raised.
    """
    from console import personal_login
    rows = {'claude': 'https://claude.example.test'}

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, args=None):
            return type('R', (), {'fetchone': lambda self: (rows.get(args[0]),)})()

    monkeypatch.setenv('DATABASE_URL', 'postgresql://unused:unused@127.0.0.1:1/unused')
    monkeypatch.setattr(personal_login.psycopg, 'connect', lambda dsn: Connection())
    assert personal_login.provisioned_personal_client('claude', 'https://claude.example.test') \
        == 'rokorag-personal-claude'
    for provider, origin in (('claude', 'https://moved.example.test'),
                             ('openai', 'https://chatgpt.example.test')):
        with pytest.raises(personal_login.PersonalRoutingError, match='Rerun server setup'):
            personal_login.provisioned_personal_client(provider, origin)


def _browser_flow():
    """The pinned image's default browser flow, flattened as the API returns it."""
    rows = [('auth-cookie', 0, 'ALTERNATIVE', False),
            ('kerberos', 0, 'DISABLED', False),
            ('identity-provider-redirector', 0, 'ALTERNATIVE', False),
            ('organization', 0, 'ALTERNATIVE', True),
            ('browser-conditional-organization', 1, 'CONDITIONAL', True),
            ('condition-user-configured', 2, 'REQUIRED', False),
            ('organization-identity-first-login', 2, 'ALTERNATIVE', False),
            ('forms', 0, 'ALTERNATIVE', True),
            ('auth-username-password-form', 1, 'REQUIRED', False),
            ('browser-conditional-2fa', 1, 'CONDITIONAL', True),
            ('condition-user-configured', 2, 'REQUIRED', False),
            ('condition-credential', 2, 'REQUIRED', False),
            ('auth-otp-form', 2, 'ALTERNATIVE', False),
            ('webauthn-authenticator', 2, 'DISABLED', False),
            ('recovery-authentication-code', 2, 'DISABLED', False)]
    return [{'providerId': p, 'level': l, 'requirement': r, 'authenticationFlow': s,
             'displayName': p, 'id': f'e{i}'} for i, (p, l, r, s) in enumerate(rows)]


class FlowClient:
    """Reproduces the pinned Keycloak behaviour that broke sign-in: promoting an
    execution to REQUIRED moves it ahead of its siblings, so the second-factor
    branch can end up before the password branch. Keycloak refuses such a flow at
    /auth with HTTP 400 and never renders a login page."""

    def __init__(self, *, master_flows=None, raise_priority_moves=True):
        self.realms = {'rokorag': {'browserFlow': 'browser', 'passwordPolicy': ''},
                       'master': {'browserFlow': 'browser', 'passwordPolicy': ''}}
        self.flows = {'rokorag': {'browser': _browser_flow()},
                      'master': {'browser': _browser_flow()}}
        if master_flows is not None:
            self.flows['master'] = master_flows
        self.raise_priority_moves = raise_priority_moves
        self.priority_calls = 0

    @staticmethod
    def _span(executions, index):
        """Half-open range covering an execution and everything nested inside it."""
        level = executions[index]['level']
        end = index + 1
        while end < len(executions) and executions[end]['level'] > level:
            end += 1
        return index, end

    @classmethod
    def _siblings(cls, executions, index):
        level = executions[index]['level']
        start = index
        while start > 0 and executions[start - 1]['level'] >= level:
            start -= 1
        end = index
        while end + 1 < len(executions) and executions[end + 1]['level'] >= level:
            end += 1
        return [i for i in range(start, end + 1) if executions[i]['level'] == level]

    @classmethod
    def _move(cls, executions, index, target):
        start, stop = cls._span(executions, index)
        block = executions[start:stop]
        rest = executions[:start] + executions[stop:]
        position = target if target < start else target - (stop - start)
        rest[position:position] = block
        executions[:] = rest

    def _request(self, method, path, body=None, expected=None):
        parts = path.strip('/').split('/')
        realm = parts[2]
        if len(parts) == 3 and method == 'GET':
            return (200, dict(self.realms[realm])) if realm in self.realms else (404, None)
        if len(parts) == 3 and method == 'PUT':
            self.realms[realm].update(body or {})
            return 204, None
        if len(parts) == 4 and parts[3] == 'clients':
            return 200, []
        if len(parts) == 5 and parts[4] == 'flows':
            return 200, [{'alias': alias, 'id': 'flow-' + alias}
                         for alias in self.flows[realm]]
        if len(parts) == 7 and parts[6] == 'copy':
            if parts[5] not in self.flows[realm]:
                return 404, None      # The pinned image 404s on an unknown source flow.
            # Execution ids are unique per flow, as they are in Keycloak.
            self.flows[realm][body['newName']] = [
                dict(e, id=f"{body['newName']}-{e['id']}") for e in self.flows[realm][parts[5]]]
            return 201, None
        if len(parts) == 7 and parts[4] == 'flows' and parts[6] == 'executions':
            executions = self.flows[realm][parts[5]]
            if method == 'GET':
                return 200, [dict(e) for e in executions]
            index = next(i for i, e in enumerate(executions) if e['id'] == body['id'])
            if body['requirement'] == 'REQUIRED' and executions[index]['requirement'] != 'REQUIRED':
                siblings = self._siblings(executions, index)
                if len(siblings) > 1 and siblings[0] != index:
                    self._move(executions, index, siblings[0])   # Keycloak reorders here.
            executions[index]['requirement'] = body['requirement']
            return 204, None
        if len(parts) == 7 and parts[4] == 'executions' and parts[6] == 'raise-priority':
            self.priority_calls += 1
            alias = next(a for a, rows in self.flows[realm].items()
                         if any(e['id'] == parts[5] for e in rows))
            executions = self.flows[realm][alias]
            index = next(i for i, e in enumerate(executions) if e['id'] == parts[5])
            previous = next((s for s in self._siblings(executions, index) if s < index), None)
            if previous is not None and self.raise_priority_moves:
                self._move(executions, index, previous)
            return 204, None
        raise AssertionError(f'unexpected {method} {path}')


def test_local_mfa_flow_keeps_the_password_branch_before_totp():
    # Promoting the conditional 2FA subflow to REQUIRED reorders it ahead of the
    # password form. The migration must put the password branch back in front,
    # otherwise Keycloak refuses the flow and every sign-in returns HTTP 400.
    """
    GIVEN the identity maintenance case configured with client.
    WHEN kinds.index() runs.
    THEN local mfa flow keeps the password branch before totp.
    """
    client = FlowClient()
    maintenance.configure_policy(client, require_totp=True)
    for realm in ('rokorag', 'master'):
        kinds = [e['providerId'] for e in client.flows[realm]['rokorag-local-mfa']]
        assert kinds.index('auth-username-password-form') < kinds.index('auth-otp-form'), (realm, kinds)
        assert client.realms[realm]['browserFlow'] == 'rokorag-local-mfa'
    assert client.priority_calls > 0


def test_local_mfa_flow_is_rejected_when_it_cannot_be_ordered():
    # If the ordering write does not actually move anything, the migration must fail
    # loudly instead of leaving a realm whose sign-in is unusable.
    """
    GIVEN the identity maintenance scenario where it cannot be ordered.
    WHEN pytest.raises() runs.
    THEN local mfa flow is rejected when it cannot be ordered.
    """
    client = FlowClient(raise_priority_moves=False)
    with pytest.raises(maintenance.IdentityBootstrapError,
                       match='password branch must precede the TOTP branch'):
        maintenance.configure_policy(client, require_totp=True)


def test_already_migrated_realm_with_a_broken_flow_is_repaired():
    # An installation migrated by the earlier version of this migration has the
    # version marker recorded but an unusable flow, so the migration would skip it
    # forever and sign-in would keep returning HTTP 400. Re-running it must repair
    # the order without re-applying the rest of the migration.
    """
    GIVEN identity maintenance with a broken flow is repaired.
    WHEN maintenance.configure_policy() runs.
    THEN already migrated realm with a broken flow is repaired.
    """
    client = FlowClient()
    maintenance.configure_policy(client, require_totp=True)
    for realm in ('rokorag', 'master'):
        flow = client.flows[realm]['rokorag-local-mfa']
        pw = next(e for e in flow if e['providerId'] == 'auth-username-password-form')
        flow.remove(pw)
        flow.insert(len(flow), pw)                       # the broken order
        client.realms[realm]['rokorag.local-policy-version'] = maintenance.POLICY_VERSION
        client.realms[realm]['passwordPolicy'] = 'length(20)'   # an operator choice
    assert maintenance.configure_policy(client, require_totp=True) is None
    for realm in ('rokorag', 'master'):
        kinds = [e['providerId'] for e in client.flows[realm]['rokorag-local-mfa']]
        assert kinds.index('auth-username-password-form') < kinds.index('auth-otp-form'), realm
        # Nothing else about an already-migrated realm is touched.
        assert client.realms[realm]['passwordPolicy'] == 'length(20)'


def test_policy_migration_does_not_require_advanced_administration_first():
    # 'rokorag-advanced-browser' only exists once advanced administration has been
    # configured. A fresh installation must still receive the policy instead of the
    # copy failing with 404 partway through, which left rokorag migrated and master
    # not, with no marker so the next run started from a half-applied state.
    """
    GIVEN the identity maintenance case configured with client.
    WHEN maintenance.configure_policy() runs.
    THEN policy migration does not require advanced administration first.
    """
    client = FlowClient(master_flows={'browser': _browser_flow()})
    maintenance.configure_policy(client, require_totp=True)
    assert 'rokorag-local-mfa' in client.flows['master']
    assert client.realms['master']['passwordPolicy'] == 'length(14)'
    assert client.realms['rokorag']['passwordPolicy'] == 'length(14)'


def _initialize_harness(monkeypatch, tmp_path, state):
    from contextlib import contextmanager

    @contextmanager
    def locked(config):
        yield tmp_path
    monkeypatch.setattr(host, 'locked', locked)
    actions = []

    def job(docker, config, action, values=None, credential=None, **kwargs):
        actions.append(action)
        return {'status': 'ok', 'user_id': 'bootstrap-user-id'}
    monkeypatch.setattr(host, 'job', job)
    def rotate(docker, config, root, state, **kwargs):
        # The real rotate() installs the new active generation before returning.
        actions.append('rotate')
        state['active'] = {'client_id': 'rokorag-host-maintenance-' + 'b' * 32,
                           'client_secret': 'x', 'created_at': time.time()}
    monkeypatch.setattr(host, 'rotate', rotate)
    monkeypatch.setattr(host, 'cleanup_generation', lambda *args: None)
    monkeypatch.setattr(host, 'audit', lambda *args, **kwargs: None)
    return actions


def test_deployment_checks_realm_policy_even_when_no_rotation_is_due(monkeypatch, tmp_path):
    # The realm policy migration used to run only while a maintenance credential was
    # created or rotated. An installation that already had one, and whose credential
    # was young, never revisited the realm - so a sign-in flow left unusable by an
    # earlier release survived every redeploy and the Console kept returning HTTP 400.
    """
    GIVEN the identity maintenance scenario where no rotation is due.
    WHEN host.initialize() runs.
    THEN deployment checks realm policy even when no rotation is due.
    """
    actions = _initialize_harness(monkeypatch, tmp_path, None)
    host.save(tmp_path, {'active': {'client_id': 'rokorag-host-maintenance-' + 'a' * 32,
                                    'client_secret': 'x', 'created_at': time.time()}})
    host.initialize(object(), {'stack': 'rokorag'})
    assert 'policy' in actions, actions
    assert 'rotate' not in actions  # a young credential must not be rotated


def test_deployment_checks_realm_policy_on_a_fresh_installation(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance case configured with actions.
    WHEN host.initialize() runs.
    THEN actions[:3] equals ['bootstrap-id', 'prepare', 'rotate'] and 'policy' appears
      in actions.
    """
    actions = _initialize_harness(monkeypatch, tmp_path, None)
    host.initialize(object(), {'stack': 'rokorag'})
    assert actions[:3] == ['bootstrap-id', 'prepare', 'rotate'], actions
    assert 'policy' in actions, actions



def test_rotation_does_not_forget_previous_failed_cleanup(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance case configured with state and calls.
    WHEN pytest.raises() runs.
    THEN rotation does not forget previous failed cleanup.
    """
    state = {'active': {'client_id': 'active', 'client_secret': 'secret'}, 'retiring': 'older'}
    host.save(tmp_path, state)
    calls = []
    def fail_cleanup(*args, **kwargs):
        calls.append(args)
        raise ValueError('cleanup failed')
    monkeypatch.setattr(host, 'job', fail_cleanup)
    with pytest.raises(ValueError, match='cleanup failed'):
        host.rotate(None, {}, tmp_path, state)
    assert host.read(tmp_path) == state
    assert 'pending' not in state
    assert calls[0][3] == {'client_id': 'older'}


def test_revoke_persists_each_completed_deletion(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance case configured with deleted.
    WHEN state.get() runs.
    THEN credential equals {'client_id': 'active', 'client_secret': 'a'} and ValueError
      is raised.
    """
    from contextlib import contextmanager
    @contextmanager
    def locked(config):
        yield tmp_path
    monkeypatch.setattr(host, 'locked', locked)
    monkeypatch.setattr(host, 'stop_timer', lambda name: None)
    host.save(tmp_path, {'active': {'client_id': 'active', 'client_secret': 'a'},
                         'pending': {'client_id': 'pending', 'client_secret': 'b'}, 'retiring': 'old'})
    deleted = []
    def remove(docker, config, action, values, credential):
        assert credential == {'client_id': 'active', 'client_secret': 'a'}
        if values['client_id'] == 'pending':
            raise ValueError('interrupted')
        deleted.append(values['client_id'])
    monkeypatch.setattr(host, 'job', remove)
    with pytest.raises(ValueError, match='revocation could not be confirmed'):
        host.command(None, {'stack': 'test'}, 'revoke')
    state = host.read(tmp_path)
    assert 'retiring' not in state
    assert state['active'] and state['pending']
    assert not state.get('revoked')
    monkeypatch.setattr(host, 'job', lambda d, c, a, values, credential: deleted.append(values['client_id']))
    host.command(None, {'stack': 'test'}, 'revoke')
    assert deleted == ['old', 'pending', 'active']
    assert host.read(tmp_path)['revoked']


def test_version_one_without_mfa_is_upgraded_without_changing_password_policy():
    """
    GIVEN the identity maintenance case configured with client.
    WHEN maintenance.configure_policy() runs.
    THEN version one without mfa is upgraded without changing password policy.
    """
    client = FlowClient()
    for current in client.realms.values():
        current['attributes'] = {'rokorag.local-policy-version': '1'}
        current['passwordPolicy'] = 'length(20) and digits(1)'
    maintenance.configure_policy(client)
    for current in client.realms.values():
        assert current['browserFlow'] == 'rokorag-local-mfa'
        assert current['passwordPolicy'] == 'length(20) and digits(1)'
        assert current['attributes']['rokorag.local-policy-version'] == '2'


def test_policy_action_enforces_local_mfa_in_enterprise_mode(monkeypatch):
    """
    GIVEN the identity maintenance case configured with client.
    WHEN maintenance.execute() runs.
    THEN maintenance.execute() equals {'status': 'ok'} and all() is truthy.
    """
    from types import SimpleNamespace
    client = FlowClient()
    service = SimpleNamespace(keycloak=client, get_state=lambda: SimpleNamespace(identity_mode='enterprise_oidc'))
    monkeypatch.setattr(maintenance.IdentityBootstrapService, 'from_environment', lambda: service)
    monkeypatch.setattr(maintenance, 'configure_realm_hardening', lambda admin: None)
    assert maintenance.execute('policy', {}) == {'status': 'ok'}
    assert all(r['browserFlow'] == 'rokorag-local-mfa' for r in client.realms.values())


def test_revoke_authentication_failure_preserves_generations(monkeypatch, tmp_path):
    """
    GIVEN the identity maintenance case configured with state.
    WHEN pytest.raises() runs.
    THEN revoke authentication failure preserves generations.
    """
    from contextlib import contextmanager
    @contextmanager
    def locked(config):
        yield tmp_path
    monkeypatch.setattr(host, 'locked', locked)
    state = {'active': {'client_id': 'active', 'client_secret': 'wrong'}, 'retiring': 'old'}
    host.save(tmp_path, state)
    monkeypatch.setattr(host, 'job', Mock(side_effect=ValueError('authentication unavailable')))
    with pytest.raises(ValueError, match='offline recovery'):
        host.command(None, {'stack': 'test'}, 'revoke')
    assert host.read(tmp_path) == state
