"""Audit adapter tests, plus opt-in real Keycloak/PostgreSQL acceptance in isolated containers."""
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import httpx
import psycopg
import pytest

from console.services.identity_bootstrap_service import KeycloakAdminClient
from shared import keycloak_audit as audit
from shared.native_audit import NativeAuditError


def test_source_mapping_excludes_sensitive_details_and_has_stable_ids():
    """
    GIVEN the Keycloak audit case configured with row and request.
    WHEN audit.submission() runs.
    THEN source mapping excludes sensitive details and has stable IDs.
    """
    row = dict(source_kind='user', source_id=str(uuid4()), realm_id=str(uuid4()),
        realm_name='rokorag', occurred_ms=1700000000000, event_type='LOGIN_ERROR',
        actor_user_id=None, actor_realm_id=None, client_id='console', resource_type='',
        resource_path='clients/credential-secret', failed=True, actor_display_name=None,
        details_json='password-and-token-secret', representation='password-and-token-secret')
    request = audit.submission(row)
    assert request['event_uuid'] == audit.submission(row)['event_uuid']
    assert request['outcome'] == 'failed'
    assert request['keycloak'].actor_user_id == ''
    assert request['keycloak'].resource_id == ''
    assert 'secret' not in str(request)
    assert 'REFRESH_TOKEN' not in audit.USER_EVENTS
    assert 'REFRESH_TOKEN_ERROR' in audit.USER_EVENTS


@pytest.mark.parametrize('acknowledge_source', [True, False])
def test_real_grpc_requires_source_acknowledgement(acknowledge_source):
    """
    GIVEN Keycloak audit with the supplied acknowledge source cases.
    WHEN server.start() runs.
    THEN real grpc requires source acknowledgement.
    """
    from concurrent.futures import ThreadPoolExecutor
    import grpc
    from rokorag.native.v1 import audit_pb2, audit_pb2_grpc
    from shared.audit_context import AuditContext
    from shared.native_audit import NativeAuditClient

    class Sink(audit_pb2_grpc.AuditServicer):
        def Submit(self, request, context):
            assert request.keycloak.realm_name == 'master'
            return audit_pb2.SubmitAuditResponse(event_uuid=request.event_uuid,
                source_event_id=request.keycloak.event_id if acknowledge_source else '')

    server = grpc.server(ThreadPoolExecutor(max_workers=1))
    audit_pb2_grpc.add_AuditServicer_to_server(Sink(), server)
    port = server.add_insecure_port('127.0.0.1:0')
    server.start()
    attribution = AuditContext.system()
    source = audit_pb2.KeycloakAuditSource(event_id=str(uuid4()), realm_name='master')
    try:
        args = dict(event_uuid=str(uuid4()), operation_uuid=attribution.operation_id,
            action='keycloak.admin', outcome='succeeded', reason='KEYCLOAK_REPORTED', context=attribution, keycloak=source)
        client = NativeAuditClient(f'127.0.0.1:{port}')
        if acknowledge_source:
            assert client.submit_sync(**args) == args['event_uuid']
        else:
            with pytest.raises(NativeAuditError, match='source metadata'):
                client.submit_sync(**args)
    finally:
        server.stop(0).wait()


@pytest.fixture
def live_keycloak(tmp_path):
    if not os.environ.get('ROKORAG_TEST_KEYCLOAK_AUDIT'):
        pytest.skip('Opt-in isolated Keycloak and PostgreSQL containers')
    command = json.loads(os.environ.get('ROKORAG_ENVOY_DOCKER_COMMAND', '["docker"]'))
    name = 'rokorag-kc-audit-' + uuid4().hex

    def docker(*args):
        return subprocess.check_output(command + list(args), text=True, stderr=subprocess.STDOUT, timeout=180).strip()

    image = os.environ.get('ROKORAG_TEST_KEYCLOAK_IMAGE',
        'quay.io/keycloak/keycloak:26.7.2@sha256:831330513f55695572286e521f94fcd3c7e285250ed5b848090265a33192f669')
    try:
        docker('network', 'create', name)
        docker('run', '-d', '--name', name+'-db', '--network', name, '--network-alias', 'postgres',
               '-e', 'POSTGRES_PASSWORD=isolated-test-only', '-e', 'POSTGRES_DB=audit_test',
               '--tmpfs', '/var/lib/postgresql/data', '-p', '127.0.0.1::5432', 'postgres:16-alpine')
        db_port = docker('port', name+'-db', '5432/tcp').rsplit(':', 1)[1]
        dsn = f'postgresql://postgres:isolated-test-only@127.0.0.1:{db_port}/audit_test'
        for _ in range(60):
            try:
                with psycopg.connect(dsn, connect_timeout=2, autocommit=True) as c:
                    c.execute('CREATE SCHEMA IF NOT EXISTS keycloak; CREATE SCHEMA IF NOT EXISTS admin')
                    c.execute((Path(__file__).parents[1]/'deployment/sql/migrations/admin/010_keycloak_audit_delivery.sql').read_text())
                break
            except psycopg.OperationalError:
                time.sleep(1)
        else:
            pytest.fail('Isolated PostgreSQL did not start')
        docker('run', '-d', '--name', name+'-kc', '--network', name,
               '-p', '127.0.0.1::8080', '-e', 'KC_DB=postgres',
               '-e', 'KC_DB_URL=jdbc:postgresql://postgres:5432/audit_test', '-e', 'KC_DB_SCHEMA=keycloak',
               '-e', 'KC_DB_USERNAME=postgres', '-e', 'KC_DB_PASSWORD=isolated-test-only',
               '-e', 'KC_BOOTSTRAP_ADMIN_USERNAME=test-admin', '-e', 'KC_BOOTSTRAP_ADMIN_PASSWORD=isolated-test-only',
               image, 'start-dev')
        base = 'http://127.0.0.1:' + docker('port', name+'-kc', '8080/tcp').rsplit(':', 1)[1]
        for _ in range(120):
            try:
                if httpx.get(base+'/realms/master/.well-known/openid-configuration', timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            pytest.fail('Isolated Keycloak did not start: ' + docker('logs', '--tail', '20', name+'-kc'))
        yield base, dsn, command, name
    finally:
        subprocess.run(command+['rm', '-f', '-v', name+'-kc', name+'-db'], capture_output=True, timeout=60)
        subprocess.run(command+['network', 'rm', name], capture_output=True, timeout=30)


def test_live_capture_catchup_and_setup(live_keycloak, monkeypatch):
    """
    GIVEN the Keycloak audit case configured with admin.
    WHEN httpx.post() runs.
    THEN the expected value is truthy and policy['adminEventsDetailsEnabled'] is false
      or empty.
    """
    base, dsn, command, network = live_keycloak
    admin = KeycloakAdminClient(base, 'test-admin', 'isolated-test-only')
    admin.provision_base_realm('http://localhost:9999', 'isolated-client-secret')
    admin._request('PUT', '/admin/realms/rokorag', {'sslRequired': 'none'}, expected={204})
    admin.configure_audit_history()  # Repeat provisioning must preserve history/settings.
    for realm in audit.REALMS:
        _, policy = admin._request('GET', f'/admin/realms/{realm}/events/config', expected={200})
        assert policy['eventsEnabled'] and policy['adminEventsEnabled']
        assert not policy['adminEventsDetailsEnabled']
        assert policy['eventsExpiration'] == audit.RETENTION_SECONDS
    admin._request('POST', '/admin/realms/rokorag/clients', {
        'clientId': 'audit-test', 'publicClient': True, 'directAccessGrantsEnabled': True}, expected={201})
    admin._request('POST', '/admin/realms/rokorag/users', {
        'username': 'audit-user', 'enabled': True, 'emailVerified': True, 'email': 'test@example.invalid',
        'firstName': 'Audit', 'lastName': 'Test',
        'credentials': [{'type': 'password', 'value': 'unique-password-never-in-audit', 'temporary': False}]}, expected={201})
    token_url = base + '/realms/rokorag/protocol/openid-connect/token'
    credentials = {'grant_type': 'password', 'client_id': 'audit-test', 'username': 'audit-user',
                   'password': 'unique-password-never-in-audit'}
    denied = httpx.post(token_url, data={**credentials, 'password': 'wrong-secret'})
    assert denied.status_code in (400, 401) and denied.json()['error'] == 'invalid_grant', denied.text
    tokens = httpx.post(token_url, data=credentials)
    assert tokens.status_code == 200, tokens.text
    assert httpx.post(base+'/realms/rokorag/protocol/openid-connect/logout', data={
        'client_id': 'audit-test', 'refresh_token': tokens.json()['refresh_token']}).status_code == 204
    _, users = admin._request('GET', '/admin/realms/rokorag/users?username=audit-user&exact=true', expected={200})
    admin._request('PUT', '/admin/realms/rokorag/users/'+users[0]['id']+'/reset-password',
        {'type': 'password', 'value': 'replacement-password-never-in-audit', 'temporary': False}, expected={204})
    received = []

    class Sink:
        fail = True

        def submit_sync(self, **request):
            received.append(request)
            if self.fail:
                raise NativeAuditError('simulated lost acknowledgement', 'AUDIT_CONNECTIVITY_FAILED')
            return request['event_uuid']

    sink = Sink()
    with audit.connect(dsn) as c:
        with pytest.raises(NativeAuditError):
            audit.drain(c, sink)
        assert c.execute('SELECT count(*) AS n FROM admin.keycloak_audit_receipts').fetchone()['n'] == 0
    first = received[0]['event_uuid']
    sink.fail = False
    with audit.connect(dsn) as c:
        while audit.drain(c, sink) == 20:
            pass
        assert received[1]['event_uuid'] == first  # Restart/retry reuses identity.
        assert audit.drain(c, sink) == 0
        with audit.connect(dsn) as other:
            c.execute('SELECT pg_advisory_lock(%s)', (audit.LOCK_ID,))
            assert audit.drain(other, sink) == 0
            c.execute('SELECT pg_advisory_unlock(%s)', (audit.LOCK_ID,))
        c.execute("UPDATE admin.keycloak_audit_status SET checked_at=now()-interval '91 days'")
        audit.drain(c, sink)
        assert audit.diagnostics(dsn)['possible_history_loss']
        raw = c.execute('SELECT details_json_long_value FROM keycloak.event_entity').fetchall()
        assert 'unique-password-never-in-audit' not in str(raw)
        assert not c.execute('SELECT 1 FROM keycloak.admin_event_entity WHERE representation IS NOT NULL').fetchone()
    events = [r['keycloak'].event_type for r in received]
    assert {'LOGIN', 'LOGIN_ERROR', 'LOGOUT', 'CREATE', 'ACTION'} <= set(events)
    assert {'master', 'rokorag'} <= {r['keycloak'].realm_name for r in received}
    assert 'unique-password-never-in-audit' not in str(received)
    assert tokens.json()['access_token'] not in str(received)

    # Exercise setup's real event creation and receipt wait using a concurrent forwarder.
    import threading
    from console.services.keycloak_audit_setup import verify
    monkeypatch.setenv('DATABASE_URL', dsn)
    monkeypatch.setenv('KEYCLOAK_URL', base)
    monkeypatch.setenv('KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME', 'test-admin')
    monkeypatch.setenv('KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD', 'isolated-test-only')
    stopped = threading.Event()

    def forward():
        with audit.connect(dsn) as c:
            while not stopped.wait(0.2):
                audit.drain(c, sink)

    thread = threading.Thread(target=forward)
    thread.start()
    try:
        verify(timeout=20)
        verify(timeout=20)
        if image := os.environ.get('ROKORAG_TEST_CONSOLE_IMAGE'):
            verify_mounted_secrets(command, network, image)
    finally:
        stopped.set()
        thread.join(10)
    # No running forwarder: setup must fail rather than treating health as delivery.
    with pytest.raises(RuntimeError, match='KEYCLOAK_AUDIT_NOT_CONFIRMED'):
        verify(timeout=0.1)
    with audit.connect(dsn) as c:
        assert c.execute('SELECT probe_client_id FROM admin.keycloak_audit_status').fetchone()['probe_client_id'] is None
        while audit.drain(c, sink) == 20:
            pass
        # A late commit with an earlier timestamp must not be skipped by a cursor.
        late_id = str(uuid4())
        c.execute("""INSERT INTO keycloak.event_entity(id,event_time,type,realm_id,user_id)
            SELECT %s,event_time-1000,type,realm_id,user_id FROM keycloak.event_entity
            WHERE type='LOGIN' LIMIT 1""", (late_id,))
        assert audit.drain(c, sink) == 1
        assert received[-1]['keycloak'].event_id == late_id
        # Schema drift must fail loudly, without a receipt for unreadable history.
        c.execute('ALTER TABLE keycloak.admin_event_entity RENAME resource_type TO changed_resource_type')
        try:
            with pytest.raises(psycopg.errors.UndefinedColumn):
                audit.drain(c, sink)
        finally:
            c.execute('ALTER TABLE keycloak.admin_event_entity RENAME changed_resource_type TO resource_type')


def verify_mounted_secrets(command, network, image):
    """Run the deployment invocation in Console, with secrets only in a mount."""
    import io
    import tarfile
    from scripts.deployment.docker_operations import verify_keycloak_audit, DeploymentError

    name = network + '-console'
    mapping = json.dumps({
        'DATABASE_URL': 'postgresql://postgres:@@SECRET:POSTGRES_PASSWORD@@@postgres:5432/audit_test',
        'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD': '@@SECRET:KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD@@'})

    class Docker:
        def run(self, *args, check=True):
            if args[0] == 'ps':
                return name
            result = subprocess.run(command + list(args), capture_output=True, text=True, timeout=150)
            if args[0] == 'exec' and args[2] == '/usr/local/bin/rokorag-secret-entrypoint':
                assert result.stdout.startswith('{'), (result.stdout, result.stderr)
            if check and result.returncode:
                raise DeploymentError('Isolated container command failed')
            return result.stdout

    docker = Docker()
    try:
        docker.run('run', '-d', '--name', name, '--network', network,
            '--tmpfs', '/run/secrets', '--entrypoint', '/bin/sleep',
            '-e', 'ROKORAG_SECRET_ENV=' + mapping,
            '-e', 'KEYCLOAK_URL=http://' + network + '-kc:8080',
            '-e', 'KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME=test-admin', image, '600')
        # Copy into the isolated tmpfs, not the image or container environment.
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode='w') as tar:
            for key in ('POSTGRES_PASSWORD', 'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD'):
                value = b'isolated-test-only'
                info = tarfile.TarInfo('run/secrets/' + key)
                info.size, info.mode = len(value), 0o444
                tar.addfile(info, io.BytesIO(value))
            path = Path(__file__).parents[1] / 'console/services/keycloak_audit_setup.py'
            tar.add(path, arcname='app/console/services/keycloak_audit_setup.py')
        subprocess.run(command + ['exec', '-i', '--user', '0', name, 'tar', '-xf', '-', '-C', '/'],
                       input=archive.getvalue(), check=True,
                       capture_output=True, timeout=30)
        # The old invocation must fail at configuration, proving env is absent.
        old = json.loads(docker.run('exec', name, '/app/.venv/bin/python', '-m',
            'console.services.keycloak_audit_setup', check=False))
        assert old['stage'] == 'configuration'
        verify_keycloak_audit(docker, {'stack': 'isolated', 'native_agent': True})
        verify_keycloak_audit(docker, {'stack': 'isolated', 'native_agent': True})
    finally:
        subprocess.run(command + ['rm', '-f', '-v', name], capture_output=True, timeout=30)


@pytest.mark.parametrize('output, expected', [
    ('{"status":"KEYCLOAK_AUDIT_NOT_CONFIRMED","stage":"authentication"}', 'authenticate'),
    ('{"status":"KEYCLOAK_AUDIT_NOT_CONFIRMED","stage":"delivery"}', 'confirm delivery'),
    ('{"stage":"password-secret"}', 'Cannot run'),
    ('password-secret', 'Cannot run'),
    ('[]', 'Cannot run'),
])
def test_setup_reports_only_safe_failure_stages(output, expected, monkeypatch):
    """
    GIVEN Keycloak audit with the supplied output, expected cases.
    WHEN pytest.raises() runs.
    THEN setup reports only safe failure stages.
    """
    monkeypatch.setattr('scripts.deployment.identity_maintenance.initialize', lambda *args: None)
    monkeypatch.setattr('scripts.deployment.identity_maintenance.call', lambda *args: json.loads(output))
    from unittest.mock import Mock
    from scripts.deployment.docker_operations import verify_keycloak_audit, DeploymentError
    docker = Mock()
    docker.run.side_effect = ['console-id', output]
    with pytest.raises(DeploymentError, match=expected) as error:
        verify_keycloak_audit(docker, {'stack': 'test', 'native_agent': True})
    assert 'password-secret' not in str(error.value)
