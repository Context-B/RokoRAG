"""Disposable Docker contract and physical recovery tests; no production stack.

Missing Docker/images are failures, not skips. All resources have a unique test
label and cleanup only removes resources from this invocation.
"""
import argparse
import json
from pathlib import Path
import secrets
import sys
import subprocess
import tempfile
import time
from types import SimpleNamespace
import uuid

if not __package__:
    # Direct script execution starts with the scripts directory on sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.deployment import backups, docker_operations as operations
from scripts.deployment.backup_store import Store
from scripts.deployment.databasus_api import Client, DockerTransport, physical_policy
from scripts.deployment.backup_verify import verify


def wait(check, message, timeout=180):
    deadline = time.monotonic() + timeout
    while True:
        try:
            result = check()
            if result:
                return result
        except (ValueError, operations.DeploymentError):
            pass
        if time.monotonic() > deadline:
            raise ValueError(message)
        time.sleep(2)


def main():
    """Run disposable backup and recovery checks using the parsed CLI options.

    Write evidence under the requested output directory and return the suite
    exit status. Without a context override, Docker selects the engine.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--docker-context')
    parser.add_argument('--output', type=Path, default=Path('.local/backup-tests'))
    args = parser.parse_args()
    docker = operations.Docker(args.docker_context)
    docker.run('version', '--format', '{{.Server.Version}}')
    template = json.loads(operations.TEMPLATE.read_text())
    images = {name: template['services'][name]['image'] for name in ('postgres', 'databasus')}
    for image in images.values():
        if not docker.inspect('image', image):
            docker.run('pull', image)
    guard = (operations.ROOT / 'deployment/swarm/backup-mount-guard.sh').read_bytes().replace(b'\r\n', b'\n')
    refused = subprocess.run(docker.command(['run', '--rm', '-i', '--network', 'none',
        '--env', 'ROKORAG_BACKUP_MOUNT_FSTYPE=nfs4', '--env', 'ROKORAG_BACKUP_MOUNT_SOURCE=fixture:/backups',
        '--entrypoint', '/bin/sh', images['databasus'], '-s']), input=guard, capture_output=True, timeout=60)
    if refused.returncode != 78:
        raise ValueError('The Databasus startup guard did not reject a missing remote mount.')
    identity = uuid.uuid4().hex
    stack = 'rokorag-backup-test-' + identity[:12]
    label = 'com.rokorag.backup-test=' + identity
    network = stack + '_swarm'
    containers = []
    args.output.mkdir(parents=True, exist_ok=True)
    result = dict(passed=False, scope='Pinned API and local physical backup/PITR/pgvector; not remote-storage acceptance.')
    try:
        docker.run('network', 'create', '--internal', '--label', label, network)
        for service in ('postgres', 'databasus'):
            name = stack + '_' + service
            command = ['run', '-d', '--name', name, '--label', label,
                       '--label', 'com.docker.swarm.service.name=' + name,
                       '--network', network, '--network-alias', service]
            if service == 'postgres':
                command += ['--env', 'POSTGRES_HOST_AUTH_METHOD=trust']
            command += [images[service]]
            if service == 'postgres':
                command += ['postgres', '-c', 'wal_level=replica', '-c', 'summarize_wal=on',
                            '-c', 'max_wal_senders=10', '-c', 'max_replication_slots=10']
            docker.run(*command)
            containers.append(name)
        pg, db = containers
        wait(lambda: docker.run('exec', pg, 'pg_isready').strip(), 'PostgreSQL did not start.')
        wait(lambda: docker.run('exec', db, 'databasus', 'healthcheck').strip(), 'Databasus did not start.')
        config = dict(stack=stack, settings=dict(POSTGRES_USER='postgres'))
        password = secrets.token_urlsafe(32)
        backups.prepare(docker, config, password, owner=identity)
        backups.prepare(docker, config, password, owner=identity)
        docker.run('exec', '-i', pg, 'psql', '-X', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres', input=
                   'CREATE DATABASE rokorag;\n\\connect rokorag\nCREATE EXTENSION vector;\n')
        client = Client(DockerTransport(docker, db), dict(email='test@backup.invalid', password=secrets.token_urlsafe(32)))
        client.check_version()
        client.token = client.public('POST', '/users', client.credentials | {'name': 'Isolated backup test'})['token']
        workspace = client.request('POST', '/workspaces', dict(name='Isolated recovery test'))['id']
        storage = client.request('POST', '/storages', dict(workspaceId=workspace, name='Fixture volume', settings=dict(type='LOCAL')))['id']
        database = client.request('POST', '/databases', dict(workspaceId=workspace, name='Fixture PostgreSQL', notifierIds=[], settings=dict(
            type='POSTGRES_PHYSICAL', host='postgres', port=5432, username='rokorag_backup', password=password,
            sslMode='disable', sshTunnel=dict(isEnabled=False), backupType='FULL_INCREMENTAL_WAL_STREAM')))['id']
        client.request('PUT', '/backup-configs/' + database, physical_policy(storage))
        client.request('POST', '/physical-backups', dict(databaseId=database, kind='FULL'))
        print('Waiting for the first physical backup (disposable fixture).', flush=True)
        wait(lambda: next(client.pages('/physical-backups', databaseId=database, type='FULL', status='COMPLETED'), None),
             'Initial physical backup did not complete.', timeout=300)
        with tempfile.TemporaryDirectory() as directory:
            class ReportingStore(Store):
                def progress(self, *args, **kwargs):
                    print(args[2], flush=True)
                    return super().progress(*args, **kwargs)
            store = ReportingStore(directory)
            store.put('state', dict(database_id=database, fingerprint='fixture'))
            job = dict(id=store.enqueue('verify', {}))
            verify(SimpleNamespace(docker=docker, config=config, store=store), client, job)
            result.update(passed=True, verification=store.get('state')['verification'])
        print('Physical backup, PITR before/after markers and pgvector recovery passed.', flush=True)
        return 0
    except Exception as error:
        result['error_type'] = type(error).__name__
        print('Backup integration failed: ' + type(error).__name__, flush=True)
        raise
    finally:
        (args.output / 'result.json').write_text(json.dumps(result, indent=2))
        for name in reversed(containers):
            docker.run('rm', '-f', '-v', name, check=False)
        docker.run('network', 'rm', network, check=False)


if __name__ == '__main__':
    raise SystemExit(main())
