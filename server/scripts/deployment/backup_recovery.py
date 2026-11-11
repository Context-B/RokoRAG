"""Encrypted host recovery packages; private recovery identities are never saved."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import threading

from scripts.deployment import backups, docker_operations as operations
from scripts.deployment import backup_package
from scripts.deployment.backup_store import timestamp
from scripts.deployment.ingress_manager import write
from scripts.deployment.installation_paths import installation_directory


def stream_command(docker, arguments, path, max_bytes, timeout=120):
    process = subprocess.Popen(docker.command(arguments), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    timer = threading.Timer(timeout, process.kill)
    timer.start()
    try:
        count = 0
        with Path(path).open('xb') as output:
            while data := process.stdout.read(1024 * 1024):
                count += len(data)
                if count > max_bytes:
                    raise ValueError('Recovery snapshot exceeds the available disk budget.')
                output.write(data)
        if process.wait(timeout=10) != 0:
            raise ValueError('Recovery snapshot could not be completed.')
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()


def generate_key(manager):
    if manager.store.active():
        raise ValueError('Wait for the current backup operation before generating a key.')
    state = manager.store.get('state', {})
    if manager.store.get('recipient') and state.get('key_verified'):
        raise ValueError('A recovery key is already enrolled; rotation requires verifying a replacement recovery package.')
    recipient, identity = backup_package.generate_key()
    manager.store.put('recipient', recipient)
    state.update(key_verified=False, package={})
    manager.store.put('state', state)
    return dict(private_key=identity, recipient=recipient)


def resume_databasus(manager):
    """Repair an interrupted cold snapshot before processing any further jobs."""
    if manager.store.get('databasus_paused'):
        name = manager.config['stack'] + '_databasus'
        manager.docker.run('service', 'scale', name + '=1')
        operations.wait_services(manager.docker, [name], 180)
        manager.store.put('databasus_paused', False)


def export_secrets(manager, job, image, target):
    docker = manager.docker
    name = 'rokorag-secret-export-' + job['id']
    label = 'com.rokorag.backup-job=' + job['id']
    node = docker.run('info', '--format', '{{.Swarm.NodeID}}').strip()
    command = ['service', 'create', '--detach', '--name', name, '--label', label,
               '--container-label', label, '--constraint', 'node.id==' + node,
               '--restart-condition', 'none', '--limit-memory', '128m', '--limit-cpu', '0.5',
               '--entrypoint', 'sleep']
    previous = docker.inspect('service', name)
    if previous:
        if previous['Spec'].get('Labels', {}).get('com.rokorag.backup-job') != job['id']:
            raise ValueError('The secret-export service name belongs to another operation.')
        docker.run('service', 'rm', name)
    for key, reference in manager.config.get('secrets', {}).items():
        if not re.fullmatch(r'[a-zA-Z0-9_]+', key) or not re.fullmatch(r'[a-zA-Z0-9_.-]+', reference['name']):
            raise ValueError('Invalid deployment secret reference.')
        command.extend(['--secret', f'source={reference["name"]},target={key}'])
    try:
        # No public ports or application command: this task only exposes an
        # immutable secret snapshot to the host's authenticated Docker client.
        docker.run(*command, image, '300')
        operations.wait_services(docker, [name], 60)
        ids = docker.run('ps', '--filter', 'label=com.docker.swarm.service.name=' + name,
                         '--format', '{{.ID}}').split()
        if len(ids) != 1:
            raise ValueError('Cannot locate the private secret-export task.')
        stream_command(docker, ['exec', ids[0], 'tar', '-C', '/run/secrets', '-cf', '-', '.'], target, 16 * 1024**2)
    finally:
        service = docker.inspect('service', name)
        if service and service['Spec'].get('Labels', {}).get('com.rokorag.backup-job') == job['id']:
            docker.run('service', 'rm', name, check=False)


def create_package(manager, job):
    recipient = manager.store.get('recipient')
    configuration = manager.store.get('configuration')
    if not recipient or not configuration:
        raise ValueError('Generate a recovery key and configure storage first.')
    docker, config = manager.docker, manager.config
    task = backups.container(docker, config['stack'], 'databasus')
    info = docker.inspect('container', task)
    mounts = [item for item in info['Mounts'] if item['Destination'] == '/databasus-data' and item['Type'] == 'volume']
    if len(mounts) != 1:
        raise ValueError('The Databasus state volume is ambiguous.')
    image = info['Config']['Image']
    free = shutil.disk_usage(manager.store.root).free
    budget = min(4 * 1024**3, (free - 5 * 1024**3) // 3)
    if budget < 512 * 1024**2:
        raise ValueError('Insufficient disk space for a recovery package.')
    manager.store.progress(job['id'], 'recovery-package', 'Creating an encrypted recovery package.')
    with tempfile.TemporaryDirectory(dir=manager.store.root, prefix='package-') as directory:
        root = Path(directory)
        files = {}
        export_secrets(manager, job, image, root / 'secrets.tar')
        files['swarm-secrets.tar'] = root / 'secrets.tar'
        # Persist intent before stopping the service. A host-service restart
        # resumes Databasus before attempting this job again.
        manager.store.put('databasus_paused', True)
        try:
            docker.run('service', 'scale', '--detach=false', config['stack'] + '_databasus=0')
            stream_command(docker, ['run', '--rm', '--network', 'none', '--read-only',
                '--mount', f'type=volume,source={mounts[0]["Name"]},target=/snapshot,readonly',
                '--entrypoint', 'tar', image, '-C', '/snapshot', '-cf', '-', 'pgdata', 'secret.key'],
                root / 'databasus.tar', budget)
        finally:
            resume_databasus(manager)
        files['databasus-state.tar'] = root / 'databasus.tar'
        write(root / 'settings.json', manager.settings.read_bytes())
        files['settings.json'] = root / 'settings.json'
        saved = operations.state_path(manager.settings)
        write(root / 'deployment-state.json', saved.read_bytes())
        files['deployment-state.json'] = root / 'deployment-state.json'
        private = {name: manager.store.get(name) for name in
                   ('credentials', 'configuration', 'state', 'expected_policy', 'recipient', 'created_instance')}
        write(root / 'backup-manager.json', json.dumps(private))
        files['backup-manager.json'] = root / 'backup-manager.json'
        installation = installation_directory(config['stack'])
        for name in ('identity', 'ingress'):
            location = installation / name
            if location.exists():
                for path in location.rglob('*'):
                    if path.is_symlink():
                        raise ValueError('Recovery settings contain a symbolic link; snapshot refused.')
                    if path.is_file() and 'control' not in path.relative_to(location).parts:
                        files['host/' + str(path.relative_to(installation)).replace('\\', '/')] = path
        name = 'package-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + secrets.token_hex(16) + '.tar.age'
        encrypted = root / name
        metadata = dict(installation=config['stack'], created_at=timestamp(), databasus_image=image,
                        database_id=private['state']['database_id'], scope='PostgreSQL and deployment credentials')
        backup_package.create(encrypted, files, metadata, recipient)
        remote = manager.remote(configuration['storage'])
        remote.upload(encrypted, name)
        remote.download(name, root / 'downloaded.age')
        if backup_package.checksum(encrypted) != backup_package.checksum(root / 'downloaded.age'):
            raise ValueError('The uploaded recovery package failed its read-back checksum.')
        state = manager.store.get('state', {})
        state['package'] = dict(name=name, created_at=metadata['created_at'],
            sha256=backup_package.checksum(encrypted), verified=state.get('key_verified') is True)
        manager.store.put('state', state)
        if state.get('key_verified'):
            prune_packages(remote, name)


def prune_packages(remote, latest):
    """Keep the newest package from seven UTC days plus the just-created one."""
    packages = remote.list_packages()
    days, keep, managed = set(), {latest}, set()
    for package in packages:
        match = re.fullmatch(r'package-(\d{8})T\d{6}Z-[a-f0-9]{32}\.tar\.age', package['name'])
        if not match:
            continue
        managed.add(package['name'])
        day = match[1]
        if day not in days and len(days) < 7:
            keep.add(package['name'])
            days.add(day)
    for package in packages:
        if package['name'] in managed and package['name'] not in keep:
            remote.delete(package['name'])


def verify_key(manager, identity):
    if manager.store.active():
        raise ValueError('Wait for the current backup operation before verifying a key.')
    state = manager.store.get('state', {})
    package = state.get('package') or {}
    if not package.get('name'):
        raise ValueError('Create a recovery package before verifying its key.')
    configuration = manager.store.get('configuration')
    with tempfile.TemporaryDirectory(dir=manager.store.root, prefix='key-check-') as directory:
        root = Path(directory)
        manager.remote(configuration['storage']).download(package['name'], root / 'package.age')
        if backup_package.checksum(root / 'package.age') != package['sha256']:
            raise ValueError('The remote recovery package failed its checksum.')
        with backup_package.verified(root / 'package.age', identity, directory=root) as (_, manifest):
            if manifest['metadata']['installation'] != manager.config['stack']:
                raise ValueError('This package belongs to a different installation.')
    state['key_verified'] = True
    state['package']['verified'] = True
    manager.store.put('state', state)
    return dict(verified=True)
