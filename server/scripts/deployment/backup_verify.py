"""Isolated physical/PITR drill using the exact running PostgreSQL image."""
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
import time
import uuid

from scripts.deployment import backups
from scripts.deployment.backup_package import safe_name
from scripts.deployment.backup_store import timestamp


# Share the isolated server's existing startup allowance with WAL replay.
RECOVERY_TIMEOUT_SECONDS = 600


def extract(source, target, budget):
    """Unpack only ordinary files/directories, with a decompressed size bound."""
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    count, names = 0, set()
    with tarfile.open(fileobj=source, mode='r|') as archive:
        for entry in archive:
            name = entry.name.removeprefix('./').rstrip('/')
            if not name and entry.isdir():
                continue
            if not safe_name(name) or name in names or not (entry.isdir() or entry.isfile()):
                raise ValueError('The restore archive contains an unsafe member.')
            names.add(name)
            count += entry.size
            if count > budget or len(names) > 1000000:
                raise ValueError('The restore archive exceeds its extraction budget.')
            path = target.joinpath(*name.split('/'))
            if entry.isdir():
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
            else:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with archive.extractfile(entry) as stream, path.open('xb') as output:
                    shutil.copyfileobj(stream, output, length=1024 * 1024)
    return count


def unpack_bundle(bundle, root, budget):
    with Path(bundle).open('rb') as source:
        used = extract(source, root / 'bundle', budget)
    manifest = root / 'bundle/MANIFEST.sha256'
    if not manifest.is_file():
        raise ValueError('The physical restore set has no transfer manifest.')
    for line in manifest.read_text().splitlines():
        match = re.fullmatch(r'([a-fA-F0-9]{64}) [ *](.+)', line)
        if not match or not safe_name(match[2]):
            raise ValueError('Invalid physical restore manifest.')
        with (root / 'bundle' / match[2]).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != match[1].lower():
                raise ValueError('The physical restore set failed its checksum.')
    names = ['full']
    while (root / 'bundle' / f'incr-{len(names)}').is_dir():
        names.append(f'incr-{len(names)}')
    for name in names:
        directory = root / 'bundle' / name
        files = list(directory.glob('base.tar*'))
        if len(files) != 1:
            raise ValueError('The physical restore chain is incomplete.')
        blob = files[0]
        with blob.open('rb') as raw:
            if blob.suffix == '.zst':
                import zstandard
                with zstandard.ZstdDecompressor().stream_reader(raw) as source:
                    used += extract(source, root / 'recon' / name, budget - used)
            elif blob.suffix == '.gz':
                with gzip.GzipFile(fileobj=raw) as source:
                    used += extract(source, root / 'recon' / name, budget - used)
            else:
                used += extract(raw, root / 'recon' / name, budget - used)
        shutil.copyfile(directory / 'backup_manifest', root / 'recon' / name / 'backup_manifest')
    wal = root / 'wal'
    wal.mkdir()
    for blob in (root / 'bundle/wal').glob('*'):
        name = blob.name.removesuffix('.zst')
        if not re.fullmatch(r'[0-9A-F]{24}|[0-9A-F]{8}\.history', name):
            raise ValueError('Invalid WAL archive member.')
        with blob.open('rb') as raw, (wal / name).open('xb') as output:
            if blob.suffix == '.zst':
                import zstandard
                source = zstandard.ZstdDecompressor().stream_reader(raw)
            else:
                source = raw
            with source:
                while data := source.read(1024 * 1024):
                    used += len(data)
                    if used > budget:
                        raise ValueError('WAL exceeds the restore disk budget.')
                    output.write(data)
    return names


def _wait_for_recovery(sql, container: str, deadline: float) -> None:
    """Wait for the container's SQL status to report recovery complete.

    The SQL callback takes a container name and query and returns stripped
    psql output. Propagate query failures and reject unexpected status values.
    The deadline uses the monotonic clock shared with server startup.
    """
    while time.monotonic() < deadline:
        state = sql(container, 'SELECT pg_is_in_recovery()')
        if state == 'f':
            return
        if state != 't':
            raise ValueError('PostgreSQL returned an unexpected recovery status.')
        # Hot standby can answer read-only queries while WAL replay continues.
        # Poll at one-second intervals without sleeping beyond the deadline.
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(1, remaining))
    raise TimeoutError('Point-in-time recovery did not finish within the PostgreSQL startup and WAL replay deadline.')


def verify(manager, client, job):
    docker, config = manager.docker, manager.config
    state = manager.store.get('state', {})
    if not state.get('database_id'):
        raise ValueError('Configure backups before verifying recovery.')
    started = time.monotonic()
    pg = backups.container(docker, config['stack'], 'postgres')
    image = docker.run('inspect', '--format', '{{.Image}}', pg).strip()
    user = config['settings'].get('POSTGRES_USER', 'rokorag')
    def sql(task, statement, database='postgres'):
        return docker.run('exec', '-i', task, 'psql', '-X', '-At', '-v', 'ON_ERROR_STOP=1',
                          '-U', user, '-d', database, input=statement).strip()
    marker = uuid.uuid4().hex
    sql(pg, 'CREATE SCHEMA IF NOT EXISTS rokorag_backup_verification; '
        'CREATE TABLE IF NOT EXISTS rokorag_backup_verification.markers '
        '(id text PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT clock_timestamp()); '
        f"INSERT INTO rokorag_backup_verification.markers(id) VALUES ('{marker}-before');")
    target = sql(pg, 'SELECT clock_timestamp();')
    # The second transaction commits strictly after the chosen PITR target.
    sql(pg, f"INSERT INTO rokorag_backup_verification.markers(id) VALUES ('{marker}-after'); SELECT pg_switch_wal();")
    expected = sql(pg, "SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate ORDER BY datname").splitlines()
    manager.store.progress(job['id'], 'wal', 'Waiting for the verification markers to reach remote WAL storage.')
    deadline = time.monotonic() + 300
    while True:
        wal = client.request('GET', '/wal-streams/' + state['database_id'] + '/statistics?period=HOUR')
        latest = wal.get('latestRestorableAt')
        if latest and datetime.fromisoformat(latest) > datetime.fromisoformat(target):
            break
        if time.monotonic() >= deadline:
            raise ValueError('WAL did not reach remote storage within the five-minute target.')
        time.sleep(5)
    manager.store.progress(job['id'], 'restore-download', 'Downloading an authenticated physical restore set.')
    token = client.request('POST', '/physical-restore-tokens', dict(type='POINT_IN_TIME', databaseId=state['database_id'], targetTime=datetime.fromisoformat(target).isoformat()))['token']
    name = 'rokorag-verify-' + job['id']
    volume = name + '-data'
    label = 'com.rokorag.backup-job=' + job['id']
    def cleanup():
        for kind, resource in [('container', name), ('volume', volume)]:
            found = docker.run(kind, 'inspect', '--format', '{{ index .Labels "com.rokorag.backup-job" }}' if kind == 'volume'
                               else '{{ index .Config.Labels "com.rokorag.backup-job" }}', resource, check=False).strip()
            if found == job['id']:
                docker.run(kind, 'rm', '-f', resource, check=False)
    # A restarted job repeats the drill from a clean, owned candidate rather
    # than trusting an interrupted PostgreSQL recovery as a passing result.
    cleanup()
    # Hold substantial reserve for PostgreSQL and ongoing production WAL.
    budget = min(64 * 1024**3, (shutil.disk_usage(manager.store.root).free - 5 * 1024**3) // 3)
    if budget < 512 * 1024**2:
        raise ValueError('Insufficient disk space for an isolated recovery drill.')
    manager.store.put('verification', dict(passed=False, job=job['id'], started_at=timestamp()))
    try:
        with tempfile.TemporaryDirectory(dir=manager.store.root, prefix='verify-') as temporary:
            root = Path(temporary)
            client.transport.download(token, root / 'restore.tar', budget)
            names = unpack_bundle(root / 'restore.tar', root, budget)
            if (root / 'recon/full/PG_VERSION').read_text().strip() != '18':
                raise ValueError('The recovery set is not PostgreSQL 18.')
            manager.store.progress(job['id'], 'restore', 'Assembling the physical restore set in an isolated PostgreSQL container.')
            docker.run('volume', 'create', '--label', label, volume)
            docker.run('run', '-d', '--name', name, '--label', label, '--network', 'none',
                '--memory', '2g', '--cpus', '2', '--pids-limit', '256',
                '--mount', f'type=volume,source={volume},target=/work', '--entrypoint', 'sleep', image, 'infinity')
            docker.run('cp', str(root / 'recon'), name + ':/work/recon')
            docker.run('cp', str(root / 'wal'), name + ':/work/wal')
            # Docker creates the new volume and copied files as root. Give the
            # database user ownership before it reads or writes the restore set.
            docker.run('exec', '--user', 'root', name, 'chown', '-R', 'postgres:postgres', '/work',
                       show_stderr=True)
            docker.run('exec', '--user', 'postgres', name, 'pg_combinebackup', *['/work/recon/' + item for item in names],
                       '-o', '/work/data', show_stderr=True)
            manager.store.progress(job['id'], 'restore', 'Replaying WAL in an isolated PostgreSQL container.')
            # Never reuse production archive hooks, connection strings or network
            # authentication while validating an untrusted restore candidate.
            settings = "archive_mode=off\nlisten_addresses=''\nrestore_command='cp /work/wal/%f %p'\n" + \
                "recovery_target_time='" + datetime.fromisoformat(target).isoformat() + "'\nrecovery_target_action='promote'\n"
            docker.run('exec', '-i', '--user', 'postgres', name, 'sh', '-c',
                       'cat > /work/data/postgresql.auto.conf', input=settings)
            docker.run('exec', '--user', 'postgres', name, 'touch', '/work/data/recovery.signal')
            docker.run('exec', '-i', '--user', 'postgres', name, 'sh', '-c',
                       'cat > /work/data/pg_hba.conf', input='local all all trust\n')
            recovery_deadline = time.monotonic() + RECOVERY_TIMEOUT_SECONDS
            docker.run('exec', '--user', 'postgres', name, 'pg_ctl', '-D', '/work/data', '-l', '/work/data/verification.log',
                       '-w', '-t', str(RECOVERY_TIMEOUT_SECONDS), '-o', '-c max_wal_senders=10', 'start')
            _wait_for_recovery(sql, name, recovery_deadline)
            result = sql(name, f"SELECT count(*) FILTER (WHERE id='{marker}-before'), count(*) FILTER (WHERE id='{marker}-after') FROM rokorag_backup_verification.markers")
            if result != '1|0':
                raise ValueError('The restored data did not match the requested point in time.')
            actual = sql(name, "SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate ORDER BY datname").splitlines()
            if actual != expected:
                raise ValueError('The recovered database inventory differs from production.')
            vectors = 0
            for database in actual:
                if sql(name, "SELECT count(*) FROM pg_extension WHERE extname='vector'", database) == '1':
                    if sql(name, "SELECT '[1,0]'::vector <-> '[0,1]'::vector > 1", database) != 't':
                        raise ValueError('The recovered pgvector query failed.')
                    vectors += 1
            if not vectors:
                raise ValueError('No recovered database contains the required pgvector extension.')
            elapsed = time.monotonic() - started
            if elapsed > 14400:
                raise ValueError('The database recovery exceeded the four-hour target.')
            state = manager.store.get('state', {})
            state['verification'] = dict(passed=True, finished_at=timestamp(), seconds=round(elapsed, 2),
                fingerprint=state.get('fingerprint'), image=image, target=target,
                scope='Physical database restore, PITR markers and pgvector; not full application recovery.')
            manager.store.put('state', state)
    finally:
        # Only resources bearing this exact job label may be removed.
        cleanup()
