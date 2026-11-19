"""Opt-in proof of Percona startup with the Native-style RAM key delivery."""
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4
from unittest.mock import Mock

import pytest

from scripts.deployment import docker_operations as ops, tde


def test_binary_secret_is_stored_unchanged_and_reused():
    """
    GIVEN the tde swarm case configured with keyring and docker.
    WHEN ops.provision_secrets() runs.
    THEN binary secret is stored unchanged and reused.
    """
    keyring = bytes(range(256))
    config = {'stack': 'fixture', 'secrets': {}}
    docker = Mock()
    docker.inspect.return_value = None
    ops.provision_secrets(docker, config, {'TDE_KEYRING': keyring})
    assert docker.run.call_args.kwargs['input'] == keyring
    reference = config['secrets']['TDE_KEYRING']
    docker.inspect.return_value = {'Spec': {'Labels': {'rokorag.fingerprint': reference['fingerprint']}}}
    docker.run.reset_mock()
    ops.provision_secrets(docker, config, {'TDE_KEYRING': keyring})
    docker.run.assert_not_called()


@pytest.mark.skipif(os.environ.get('RUN_TDE_BACKUP_TEST') != '1', reason='Opt-in isolated Swarm acceptance')
def test_ram_key_swarm_start_migrate_and_restart():
    """
    GIVEN the tde swarm case configured with name and root.
    WHEN subprocess.run() runs.
    THEN sql() equals 'UTF8' and sql() equals '4'.
    """
    name = 'tde-proof-' + uuid4().hex[:12]
    root = Path(__file__).resolve().parents[1]
    image = json.loads((root / 'deployment/swarm/stack.template.json').read_text())['services']['postgres']['image']
    environment = json.loads((root / 'deployment/swarm/stack.template.json').read_text())['services']['postgres']['environment']
    service = name + '_postgres'
    configs, secrets = [], []
    key_volume, holder = name + '-keys', name + '-key-holder'

    def docker(*args, data=None, check=True):
        result = subprocess.run(['docker', *args], input=data, capture_output=True, timeout=180)
        if check and result.returncode:
            pytest.fail(result.stderr.decode(errors='replace'))
        return result.stdout.decode().strip()

    def sql(query, database='rokorag'):
        container = docker('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + service)
        return docker('exec', '--user', 'postgres', container, 'psql', '-XAt', '-v', 'ON_ERROR_STOP=1',
                      '-U', 'rokorag', '-d', database, '-c', query)

    def ready():
        for _ in range(90):
            container = docker('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + service)
            if container and '\n' not in container:
                result = subprocess.run(['docker', 'exec', '--user', 'postgres', container, 'psql',
                    '-XAt', '-U', 'rokorag', '-d', 'rokorag', '-c', 'SHOW pg_tde.wal_encrypt'], capture_output=True)
                if result.returncode == 0 and result.stdout.strip() == b'on':
                    return container
            time.sleep(1)
        pytest.fail(docker('service', 'logs', service, check=False))

    try:
        docker('network', 'create', '--driver', 'overlay', '--attachable', name)
        docker('volume', 'create', name)
        docker('volume', 'create', '--driver', 'local', '--opt', 'type=tmpfs', '--opt', 'device=tmpfs',
            '--opt', 'o=noswap,size=128m,uid=26,gid=26,mode=0700', key_volume)
        # Keep the tmpfs mounted while the generator exits and the database restarts.
        docker('run', '-d', '--name', holder, '--network', 'none', '--read-only',
            '--mount', f'type=volume,source={key_volume},target=/work',
            '--entrypoint', '/bin/sleep', image, 'infinity')
        docker('exec', '--user', '26', holder, '/bin/bash', '-ec', tde.GENERATE_KEYRING)
        original_key_hash = docker('exec', holder, 'sha256sum', '/work/tde.keyring')
        # The production generator uses a temporary subdirectory; discard its database here too.
        docker('exec', '--user', '26', holder, 'rm', '-rf', '/work/data', '/work/init.log', '/work/setup.log', '/work/server.log')
        for suffix, content in [('password', b'fixed-db-test-password')]:
            secret = name + '-' + suffix
            docker('secret', 'create', secret, '-', data=content)
            secrets.append(secret)
        for filename in ('postgres-start.sh', 'postgres-init-tde.sh'):
            config = name + '-' + filename
            docker('config', 'create', config, '-', data=(root / 'deployment/swarm' / filename).read_bytes().replace(b'\r\n', b'\n'))
            configs.append(config)
        docker('service', 'create', '--name', service, '--network', name, '--user', '0',
            '--restart-condition', 'none', '--mount', f'type=volume,source={name},target=/var/lib/postgresql',
            '--secret', f'source={secrets[0]},target=POSTGRES_PASSWORD',
            '--mount', f'type=volume,source={key_volume},target=/run/rokorag-keys',
            '--config', f'source={configs[0]},target=/run/configs/postgres-start.sh',
            '--config', f'source={configs[1]},target=/docker-entrypoint-initdb.d/00-tde.sh',
            '--env', 'PGDATA=/var/lib/postgresql/18/docker', '--env', 'POSTGRES_USER=rokorag',
            '--env', 'POSTGRES_DB=rokorag', '--env', 'POSTGRES_PASSWORD_FILE=/run/secrets/POSTGRES_PASSWORD',
            '--env', 'POSTGRES_INITDB_ARGS=' + environment['POSTGRES_INITDB_ARGS'],
            '--entrypoint', '/bin/bash', image, '/run/configs/postgres-start.sh',
            'postgres', '-c', 'shared_preload_libraries=pg_tde')
        first = ready()
        assert sql('SHOW server_encoding') == 'UTF8'
        assert sql('SHOW client_encoding') == 'UTF8'
        assert sql("SELECT count(*) FROM pg_database WHERE datname IN ('rokorag', 'postgres', 'template0', 'template1') AND pg_encoding_to_char(encoding) = 'UTF8'") == '4'
        sql('CREATE TABLE proof (id integer); INSERT INTO proof VALUES (42)')
        assert sql("SELECT pg_tde_is_encrypted('proof')") == 't'
        sql('CREATE TABLE plaintext_proof (id integer)', 'postgres')
        assert sql("SELECT amname FROM pg_class JOIN pg_am ON relam=pg_am.oid WHERE relname='plaintext_proof'", 'postgres') == 'heap'
        # Build and execute the actual application's migration runner.
        docker('build', '-q', '-t', name + '-migrate', '-f', str(root / 'deployment/dbmate/Dockerfile'), str(root / 'deployment'))
        docker('run', '--rm', '--network', name, '-e',
            f'DATABASE_URL=postgresql://rokorag:fixed-db-test-password@{service}:5432/rokorag?sslmode=disable', name + '-migrate')
        # Exercise the real psycopg state round-trip, not mocked string rows.
        # The optional Console image supplies the application's Python dependencies.
        if console_image := os.environ.get('RUN_TDE_CONSOLE_IMAGE'):
            probe = b'''
import os
from unittest.mock import Mock
from console.services.identity_bootstrap_service import IdentityBootstrapRepository, IdentityBootstrapService
from console.services.identity_install import provision
repository = IdentityBootstrapRepository(os.environ['DATABASE_URL'])
keycloak = Mock()
service = IdentityBootstrapService(repository, keycloak, environment='test',
    console_public_url='https://console.example', console_client_secret='test-client-secret')
assert provision(service, 'status')['status'] == 'required'
result = provision(service, 'create', {'username': 'admin', 'email': 'admin@example.test',
    'password': 'isolated-test-password'})
assert result == {'status': 'awaiting_login_verification', 'identity_mode': 'local'}, result
keycloak.provision_local_administrator.assert_called_once()
keycloak.reset_mock()
assert provision(service, 'status')['status'] == 'awaiting_login_verification'
assert provision(service, 'create', {})['status'] == 'awaiting_login_verification'
keycloak.provision_local_administrator.assert_not_called()
print('Administrator state round-trip and retry passed')
'''
            assert 'Administrator state round-trip and retry passed' in docker('run', '--rm', '-i',
                '--network', name, '-e',
                f'DATABASE_URL=postgresql://rokorag:fixed-db-test-password@{service}:5432/rokorag?sslmode=disable',
                '--entrypoint', '/app/.venv/bin/python', console_image, '-', data=probe)
        engine = ops.Docker.__new__(ops.Docker)
        engine.prefix, engine.distribution = ['docker'], None
        tde.verify_database(engine, {'stack': name, 'settings': {}})
        docker('service', 'update', '--force', '--detach=true', service)
        for _ in range(90):
            running = docker('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + service)
            if running and running != first and '\n' not in running:
                break
            time.sleep(1)
        assert ready() != first
        assert sql('SHOW server_encoding') == 'UTF8'
        assert sql('SELECT id FROM proof') == '42'
        tde.verify_database(engine, {'stack': name, 'settings': {}})
        assert docker('exec', holder, 'sha256sum', '/work/tde.keyring') == original_key_hash
        # Simulate boot before the host loader has restored the key from Native.
        docker('service', 'scale', service + '=0')
        for _ in range(60):
            if not docker('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + service):
                break
            time.sleep(1)
        docker('exec', holder, 'mv', '/work/tde.keyring', '/work/retained.keyring')
        docker('service', 'scale', '--detach=true', service + '=1')
        for _ in range(30):
            waiting = docker('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + service)
            if waiting:
                break
            time.sleep(1)
        assert waiting
        check = subprocess.run(['docker', 'exec', waiting, 'pg_isready', '-U', 'rokorag', '-d', 'rokorag'], capture_output=True)
        assert check.returncode != 0  # PostgreSQL must not start without its key.
        docker('exec', holder, 'mv', '/work/retained.keyring', '/work/tde.keyring')
        ready()
        assert sql('SELECT id FROM proof') == '42'
    finally:
        docker('service', 'rm', service, check=False)
        for _ in range(60):
            if not docker('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + service):
                break
            time.sleep(1)
        docker('rm', '-f', holder, check=False)
        docker('volume', 'rm', key_volume, check=False)
        for kind, names in [('config', configs), ('secret', secrets), ('volume', [name]), ('network', [name]), ('image', [name + '-migrate'])]:
            for item in names:
                docker(kind, 'rm', item, check=False)
