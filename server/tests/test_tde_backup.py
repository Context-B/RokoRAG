"""Opt-in physical backup compatibility check; never touches deployed databases."""
import os
import subprocess
import tarfile
import time
from uuid import uuid4

import pytest

from scripts.deployment import backup_package, docker_operations, tde_recovery
from scripts.deployment.export_engine import publish_package, VERIFY_OPTIONS
from tests.test_swarm_deploy import configuration


@pytest.mark.skipif(os.environ.get('RUN_TDE_BACKUP_TEST') != '1',
                    reason='Set RUN_TDE_BACKUP_TEST=1 for isolated Docker backup acceptance')
def test_encrypted_physical_backup_and_recovery(tmp_path):
    """
    GIVEN an encrypted PostgreSQL database with committed vectors and an uncommitted transaction.
    WHEN its source volume is removed and recovery uses the export and private age identity.
    THEN the restored encrypted tables contain only committed data and vector search returns the original match.
    """
    image = docker_operations.render(configuration())[0]['services']['postgres']['image']
    prefix = 'rokorag-tde-test-' + uuid4().hex
    source, restored = prefix + '-source', prefix + '-restored'
    pgdata = '/var/lib/postgresql/18/docker'
    keyring = '/recovery/tde.keyring'
    transaction = None

    def docker(*args, check=True):
        result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=180)
        if check and result.returncode:
            pytest.fail(f'docker {args}:\n{result.stdout}\n{result.stderr}')
        return result

    def sql(container, query, check=True):
        return docker('exec', '--user', 'postgres', container, 'psql', '-XAt',
                      '-v', 'ON_ERROR_STOP=1', '-U', 'rokorag', '-d', 'rokorag',
                      '-c', query, check=check)

    def ready(container):
        for _ in range(60):
            if sql(container, 'SELECT 1', check=False).returncode == 0:
                return
            if docker('inspect', '-f', '{{.State.Running}}', container).stdout.strip() == 'false':
                break
            time.sleep(1)
        pytest.fail(docker('logs', container).stdout + docker('logs', container).stderr)

    def create(container):
        docker('volume', 'create', container)
        docker('create', '--name', container, '--network', 'none', '--user', '0',
               *(['--tmpfs', '/recovery:mode=0700,size=1m'] if container == restored else []),
               '--mount', f'type=volume,source={container},target={pgdata}',
               '-e', 'PGDATA=' + pgdata, '-e', 'POSTGRES_USER=rokorag',
               '-e', 'POSTGRES_DB=rokorag', '-e', 'POSTGRES_PASSWORD=fixture-password',
               '--entrypoint', '/bin/bash', image, '-c',
               'mkdir -p /recovery; chown -R postgres:postgres /recovery; ' +
               ('while [ ! -s /recovery/tde.keyring ]; do sleep 1; done; ' if container == restored else '') +
               'exec /entrypoint.sh postgres -c shared_preload_libraries=pg_tde')

    def inject_key(container, key):
        result = subprocess.run(['docker', 'exec', '-i', container, 'bash', '-ec',
            'umask 077; cat > /recovery/incoming; chown postgres:postgres /recovery/incoming; '
            'mv /recovery/incoming /recovery/tde.keyring'], input=key, capture_output=True)
        assert result.returncode == 0, 'Could not supply isolated fixture keyring'

    def assert_data(container):
        assert sql(container, 'SHOW pg_tde.wal_encrypt').stdout.strip() == 'on'
        assert sql(container, 'SHOW archive_mode').stdout.strip() == 'off'
        assert sql(container, 'SHOW restore_command').stdout.strip() == ''
        assert sql(container, 'SELECT pg_is_in_recovery()').stdout.strip() == 'f'
        assert sql(container, 'SELECT id, path FROM documents ORDER BY id').stdout.strip() == '1|fixture.pdf'
        assert sql(container, 'SELECT id, document_id, body, embedding FROM chunks ORDER BY id').stdout.splitlines() == [
            '1|1|first chunk|[1,0,0]', '2|1|second chunk|[0,1,0]']
        assert sql(container, "SELECT bool_and(a.amname = 'tde_heap') FROM pg_class c "
                   "JOIN pg_am a ON c.relam=a.oid WHERE c.relname IN ('documents','chunks')").stdout.strip() == 't'
        query = "SELECT id FROM chunks ORDER BY embedding <-> '[1,0,0]' LIMIT 1"
        assert 'chunks_embedding_idx' in sql(container, 'SET enable_seqscan=off; EXPLAIN ' + query).stdout
        assert sql(container, 'SET enable_seqscan=off; ' + query).stdout.splitlines()[-1] == '1'

    try:
        create(source)
        docker('start', source)
        ready(source)
        sql(source, "CREATE EXTENSION pg_tde; CREATE EXTENSION vector; "
            f"SELECT pg_tde_add_global_key_provider_file('fixture','{keyring}'); "
            "SELECT pg_tde_create_key_using_global_key_provider('fixture-key','fixture'); "
            "SELECT pg_tde_set_default_key_using_global_key_provider('fixture-key','fixture');")
        sql(source, 'ALTER SYSTEM SET pg_tde.wal_encrypt = on')
        docker('restart', source)
        ready(source)
        sql(source, 'CREATE TABLE documents (id integer PRIMARY KEY, path text) USING tde_heap; '
            'CREATE TABLE chunks (id integer PRIMARY KEY, document_id integer REFERENCES documents, '
            'body text, embedding vector(3)) USING tde_heap; '
            "INSERT INTO documents VALUES (1, 'fixture.pdf'); "
            "INSERT INTO chunks VALUES (1,1,'first chunk','[1,0,0]'), (2,1,'second chunk','[0,1,0]'); "
            'CREATE INDEX chunks_embedding_idx ON chunks USING hnsw (embedding vector_l2_ops)')
        assert_data(source)
        # An established installation accumulates WAL-key history across restarts.
        # A fresh cluster alone misses manifest differences in streamed backups.
        for _ in range(3):
            docker('restart', source)
            ready(source)
        print(sql(source, 'SELECT version(); SELECT extname, extversion FROM pg_extension ORDER BY extname').stdout)

        # Keep an ordinary transaction open across the backup checkpoint and copy.
        transaction = subprocess.Popen(['docker', 'exec', '--user', 'postgres', source,
            'psql', '-X', '-v', 'ON_ERROR_STOP=1', '-U', 'rokorag', '-d', 'rokorag', '-c',
            "BEGIN; INSERT INTO documents VALUES (2,'unfinished.pdf'); "
            "INSERT INTO chunks VALUES (3,2,'unfinished chunk','[0,0,1]'); SELECT pg_sleep(180)"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(30):
            if sql(source, "SELECT count(*) FROM pg_stat_activity WHERE wait_event='PgSleep'").stdout.strip() == '1':
                break
            time.sleep(1)
        else:
            pytest.fail('Fixture transaction did not start')

        docker('exec', '--user', 'postgres', source, 'bash', '-ec',
               f'mkdir /tmp/basebackup; cp -a {pgdata}/pg_tde /tmp/basebackup/')
        docker('exec', '--user', 'postgres', source, 'pg_tde_basebackup',
               '-U', 'rokorag', '-D', '/tmp/basebackup', '--format=plain',
               '--wal-method=stream', '--encrypt-wal', '--checkpoint=fast')
        assert transaction.poll() is None
        original = docker('exec', '--user', 'postgres', source, 'pg_verifybackup', '-s', '-n', '/tmp/basebackup', check=False)
        assert original.returncode != 0 and '"pg_tde/wal_keys" has size' in original.stderr
        docker('exec', '--user', 'postgres', source, 'test', '-s', '/tmp/basebackup/pg_tde/wal_keys')
        docker('exec', '--user', 'postgres', source, 'pg_verifybackup', *VERIFY_OPTIONS, '/tmp/basebackup')
        docker('exec', '--user', 'postgres', source, 'bash', '-ec',
               'cp /tmp/basebackup/PG_VERSION /tmp/version-original; echo bad >> /tmp/basebackup/PG_VERSION')
        damaged = docker('exec', '--user', 'postgres', source, 'pg_verifybackup', *VERIFY_OPTIONS, '/tmp/basebackup', check=False)
        assert damaged.returncode != 0 and 'PG_VERSION' in damaged.stderr
        docker('exec', '--user', 'postgres', source, 'cp', '/tmp/version-original', '/tmp/basebackup/PG_VERSION')
        assert sql(source, 'SELECT count(*) FROM pg_replication_slots').stdout.strip() == '0'
        docker('exec', source, 'tar', '-cf', '/tmp/database.tar', '-C', '/tmp/basebackup', '.')
        plain = tmp_path / 'database.tar'
        docker('cp', source + ':/tmp/database.tar', str(plain))
        recipient, identity = backup_package.generate_key()
        with tarfile.open(plain) as archive:
            names = {member.name.removeprefix('./') for member in archive}
        assert 'pg_tde/wal_keys' in names
        assert 'pg_tde/1664_providers' in names
        assert not {'standby.signal', 'recovery.signal'} & names
        assert not any(name.endswith(('tde.keyring', 'age-identity.txt')) for name in names)
        package = tmp_path / 'backup.age'
        key_result = subprocess.run(['docker', 'exec', source, 'cat', keyring], capture_output=True)
        assert key_result.returncode == 0, 'Could not read isolated fixture keyring'
        from datetime import datetime, timezone
        from pathlib import Path
        import json
        console = os.getenv('ROKORAG_WINDOWS_RECOVERY_CONSOLE')
        export_image = prefix + ':postgres' if console else image
        publish_package(package, plain,
                        {'backup_type': 'full', 'encryption': 'age', 'image': export_image,
                         'installation_id': str(uuid4()), 'created_at': datetime.now(timezone.utc).isoformat(),
                         'postgres_version': '18.6'}, recipient, tde_key=key_result.stdout)
        del key_result
        plain.unlink()
        docker('rm', '-f', '-v', source)
        transaction.wait(timeout=30)
        docker('volume', 'rm', source)

        if console:
            # Import the same binaries into a new WSL storage disk. The source
            # volume was removed above and the guest has no Native dependency.
            images = tmp_path / 'images.tar'
            key_file = tmp_path / 'fixture-identity.txt'
            spec = tmp_path / 'restore-test.json'
            key_file.write_text(identity, encoding='ascii')
            try:
                docker('tag', image, export_image)
                docker('save', '-o', str(images), export_image, console)
                spec.write_text(json.dumps(dict(postgres=export_image, console=console, package=str(package),
                                                images=str(images), identity_file=str(key_file))))
                project = Path(__file__).parent / 'windows-readiness'
                subprocess.run(['dotnet', 'run', '--project', str(project), '-r', 'win-x64', '--',
                                '--backup-package', str(spec)], check=True)
            finally:
                key_file.unlink(missing_ok=True)
                images.unlink(missing_ok=True)
                docker('image', 'rm', export_image, check=False)
        _, wrong_identity = backup_package.generate_key()
        with pytest.raises(ValueError, match='could not be decrypted'):
            with backup_package.verified(package, wrong_identity, directory=tmp_path):
                pytest.fail('Wrong age identity was accepted')

        create(restored)
        with backup_package.verified(package, identity, directory=tmp_path) as (files, manifest):
            assert manifest['metadata']['backup_type'] == 'full'
            # docker cp extracts this fixture tar, preserving Linux permissions.
            with (files / 'database.tar').open('rb') as stream:
                result = subprocess.run(['docker', 'cp', '-', restored + ':' + pgdata],
                                        stdin=stream, capture_output=True, timeout=180)
            assert result.returncode == 0, result.stderr
            recovered_key = tde_recovery.decrypt(files, manifest, identity)

        # The restored container has neither source storage nor a keyring yet.
        docker('start', restored)
        assert sql(restored, 'SELECT 1', check=False).returncode != 0
        inject_key(restored, recovered_key)
        ready(restored)
        assert_data(restored)
        docker('restart', restored)
        inject_key(restored, recovered_key)
        ready(restored)
        assert_data(restored)
    finally:
        for container in (source, restored):
            docker('rm', '-f', '-v', container, check=False)
            docker('volume', 'rm', container, check=False)
        if transaction is not None:
            transaction.wait(timeout=30)
