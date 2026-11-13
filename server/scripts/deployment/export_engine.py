"""Full TDE backup in a local bind mount; encrypted packages only leave staging."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from uuid import uuid4

from scripts.deployment import backup_package, export_storage as storage, tde, tde_recovery
from scripts.deployment.docker_operations import DeploymentError

CONTAINER_ROOT = '/run/rokorag-backup-export'
# Streamed WAL uses backup-specific key metadata, unlike the source manifest.
VERIFY_OPTIONS = ('-s', '-n', '--ignore=pg_tde/wal_keys')


def publish_package(destination, database_tar, metadata, recipient, *, tde_key, check=None):
    """Shared by the production exporter and isolated restore acceptance test."""
    destination = Path(destination)
    partial = destination.with_name('.' + destination.name + '.partial')
    if destination.exists() or partial.exists():
        raise storage.ExportError('Backup output already exists.')
    try:
        ciphertext, recovery = tde_recovery.seal(tde_key, recipient)
        with tempfile.TemporaryDirectory(dir=Path(database_tar).parent, prefix='sealed-key-') as directory:
            sealed = Path(directory) / 'tde.keyring.age'
            with sealed.open('xb') as stream:
                stream.write(ciphertext)
            metadata = dict(metadata, tde_recovery=recovery, recovery_tooling='tde-keyring-included',
                            external_keys_required=['age identity'])
            backup_package.create(partial, {'database.tar': Path(database_tar), tde_recovery.MEMBER: sealed},
                                  metadata, recipient, staging=Path(database_tar).parent, check=check)
        os.rename(partial, destination)
        if os.name == 'posix':
            descriptor = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        partial.unlink(missing_ok=True)


def cleanup_work(docker, root, record):
    """Stop only our recorded backend before deleting its generated staging tree."""
    import re
    job, container = record['job'], record['container']
    if not re.fullmatch('[a-f0-9]{32}', job) or not re.fullmatch('[a-f0-9]{12,64}', container):
        raise storage.ExportError('Invalid interrupted export identity; manual inspection required.')
    work = Path(root) / job
    if work.is_symlink():
        raise storage.ExportError('Interrupted staging path was replaced.')
    remote = CONTAINER_ROOT + '/' + job
    source = docker.inspect('container', container)
    if source is not None and source['State']['Running']:
        docker.run('exec', '--user', 'postgres', container, 'bash', '-ec',
            'test -f "$1/pid" || exit 0; pid=$(cat "$1/pid"); '
            'case "$pid" in *[!0-9]*|"") exit 1;; esac; '
            'test -r "/proc/$pid/cmdline" || exit 0; '
            'tr "\\0" " " < "/proc/$pid/cmdline" | grep -F -- "$1/database" >/dev/null || exit 0; '
            'kill -TERM "$pid"; for i in {1..30}; do test ! -e "/proc/$pid" && exit 0; sleep 1; done; '
            'kill -KILL "$pid"; sleep 1; test ! -e "/proc/$pid"', 'backup', remote)
    if work.exists():
        shutil.rmtree(work)
    for partial in (Path(root) / '.pending').glob('*-' + job + '.tar.age.partial'):
        if not partial.is_symlink():
            partial.unlink(missing_ok=True)


class Engine:
    def __init__(self, docker, config, root, policy, identity, progress, check, record=lambda value: None, pending=lambda value: None, *, audit_context=None):
        self.docker, self.config, self.root = docker, config, Path(root)
        self.policy, self.identity, self.progress, self.check = policy, identity, progress, check
        self.record = record
        self.pending = pending
        self.audit_context = audit_context

    def run(self):
        self.check()
        if any((self.root / '.pending').iterdir()):
            raise storage.ExportError('Local pending files require recovery before another backup can start. Inspect staging on the host.')
        last_capacity_check = [0.0]
        def guard():
            if time.monotonic() - last_capacity_check[0] >= 2:
                self.check()
                storage.require_space(self.root, self.policy)
                last_capacity_check[0] = time.monotonic()
        containers = self.docker.run('ps', '-q', '--filter',
            'label=com.docker.swarm.service.name=' + self.config['stack'] + '_postgres').split()
        if len(containers) != 1:
            raise storage.ExportError('Backup requires one running PostgreSQL container on this host.')
        container = containers[0]
        info = json.loads(self.docker.run('inspect', container))[0]
        if not any(m['Type'] == 'bind' and m['Source'] == str(self.root)
                   and m['Destination'] == CONTAINER_ROOT for m in info['Mounts']):
            raise storage.ExportError('PostgreSQL backup bind mount is missing. Rerun setup with this release.')
        host_mount = self.root.stat()
        container_mount = self.docker.run('exec', container, 'stat', '-c', '%d:%i', CONTAINER_ROOT).strip()
        if container_mount != f'{host_mount.st_dev}:{host_mount.st_ino}':
            raise storage.ExportError('PostgreSQL sees a different backup mount. Redeploy after changing host storage.')
        key_snapshot = tde_recovery.capture(self.docker, self.config, container, audit_context=self.audit_context)
        tde.verify_database(self.docker, self.config)
        user = self.config['settings'].get('POSTGRES_USER', 'rokorag')
        db = self.config['settings'].get('POSTGRES_DB', 'rokorag')
        def sql(query):
            return self.docker.run('exec', '--user', 'postgres', container, 'psql', '-XAt',
                '-v', 'ON_ERROR_STOP=1', '-U', user, '-d', db, '-c', query).strip()
        if sql("SELECT count(*) FROM pg_tablespace WHERE spcname NOT IN ('pg_default','pg_global')") != '0':
            raise storage.ExportError('Additional PostgreSQL tablespaces are not supported by backup exports.')
        size = int(sql('SELECT coalesce(sum(pg_database_size(oid)),0) FROM pg_database'))
        version = sql('SHOW server_version')
        exports, staging = self.root / '.pending', self.root
        # Database directory + database.tar + package tar + ciphertext, plus margin.
        required = max(size, self.policy.get('previous_size', 0)) * 5 + storage.GIB
        storage.require_space(staging, self.policy, required=required)
        job = uuid4().hex
        record = dict(job=job, container=container)
        self.record(record)
        work = staging / job
        work.mkdir(mode=0o700)
        os.chown(work, 26, 26)
        remote = CONTAINER_ROOT + '/' + job + '/database'
        try:
            self.progress('prepare', 'Preparing staging and copying encrypted TDE metadata.')
            try:
                self.docker.run('exec', '--user', 'postgres', container, 'bash', '-ec',
                    'mkdir "$1"; cp -a "$PGDATA/pg_tde" "$1/"', 'backup', remote)
            except DeploymentError as error:
                raise storage.ExportError('Backup staging preparation failed: ' + str(error)) from None
            self.progress('copy', 'Taking full PostgreSQL backup with encrypted streamed WAL.')
            # A named helper process can be cancelled inside the container if its
            # docker exec client dies or capacity falls below the configured reserve.
            pid = CONTAINER_ROOT + '/' + job + '/pid'
            command = self.docker.command(['exec', '--user', 'postgres', container, 'bash', '-ec',
                'echo $$ > "$1"; shift; exec "$@"', 'backup', pid, 'pg_tde_basebackup',
                '-U', user, '-D', remote, '--format=plain', '--wal-method=stream',
                '--encrypt-wal', '--checkpoint=spread'])
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 24 * 3600
                while process.poll() is None:
                    guard()
                    if time.monotonic() > deadline:
                        raise storage.ExportError('Backup exceeded the 24-hour execution limit.')
                    time.sleep(2)
                if process.returncode:
                    raise storage.ExportError('PostgreSQL physical backup failed; no completed export was published.')
            finally:
                if process.poll() is None:
                    self.docker.run('exec', '--user', 'postgres', container, 'bash', '-ec',
                        'test ! -f "$1" || kill -TERM "$(cat "$1")"', 'backup', pid)
                    process.wait(timeout=30)
            self.progress('verify', 'Verifying the PostgreSQL physical backup.')
            try:
                self.docker.run('exec', '--user', 'postgres', container, 'bash', '-ec',
                    'test -f "$1/pg_tde/wal_keys" && test ! -L "$1/pg_tde/wal_keys" && test -s "$1/pg_tde/wal_keys"',
                    'backup', remote)
                # This command reports verification diagnostics, not key bytes or credentials.
                self.docker.run('exec', '--user', 'postgres', container, 'pg_verifybackup', *VERIFY_OPTIONS, remote,
                                show_stderr=True)
            except DeploymentError as error:
                raise storage.ExportError('PostgreSQL backup verification failed: ' + str(error)) from None
            if tde_recovery.capture(self.docker, self.config, container) != key_snapshot:
                raise storage.ExportError('TDE keyring changed during backup; no completed export was published.')
            self.progress('package', 'Packaging and encrypting the completed physical backup.')
            plain = work / 'database.tar'
            with tarfile.open(plain, 'w') as archive:
                database = work / 'database'
                for path in sorted(database.rglob('*')):
                    guard()
                    if path.is_symlink() or not (path.is_file() or path.is_dir()):
                        raise storage.ExportError('Unexpected link or special file in the physical backup.')
                    member = archive.gettarinfo(str(path), arcname=path.relative_to(database).as_posix())
                    if path.is_file():
                        with path.open('rb') as stream:
                            class CheckedReader:
                                def read(self, size=-1):
                                    guard()
                                    return stream.read(size)
                            archive.addfile(member, CheckedReader())
                    else:
                        archive.addfile(member)
            metadata = dict(backup_type='full', encryption='age', image=info['Config']['Image'],
                postgres_version=version, installation_id=self.identity, created_at=datetime.now(timezone.utc).isoformat(),
                recovery_tooling='tde-keyring-included', external_keys_required=['age identity'])
            manifest = Path(__file__).resolve().parents[2] / 'release-manifest.json'
            if manifest.is_file():
                release = json.loads(manifest.read_text())
                metadata['release'] = {key: release.get(key) for key in ('version', 'sources', 'sourceVersions')}
            name = 'backup-' + self.identity + '-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + job + '.tar.age'
            target = exports / name
            publish_package(target, plain, metadata, self.policy['recipient'], tde_key=key_snapshot[0], check=guard)
            result = dict(name=name, size=target.stat().st_size, completed_at=datetime.now(timezone.utc).isoformat(),
                          tde_recovery_included=True)
            result['sha256'] = backup_package.checksum(target, guard)
            result['installation_id'] = self.identity
            self.pending(result)
            return result
        finally:
            # The path is a generated child, never a caller-supplied deletion target.
            self.check(True)
            cleanup_work(self.docker, self.root, record)
            self.record(None)
