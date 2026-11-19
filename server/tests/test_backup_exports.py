"""Replacement exports: publication, space policy, scheduling and notification boundaries."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import threading

import pytest

from scripts.deployment import export_storage as storage, backup_package
from scripts.deployment.export_engine import publish_package
from scripts.deployment.export_manager import Manager, due
from scripts.deployment.backup_store import Store

IDENTITY = '05231597-cd81-4aae-b0cb-97e19fe7207b'


def policy(**changes):
    return dict(retention='count', keep=2, space_rollover=False, reserve_gib=1,
                reserve_percent=1, hour='02:00', enabled=True, recipient='fixture', **changes)


def package(root, day):
    path = root / f'backup-{IDENTITY}-202601{day:02d}T020000Z-{"a" * 32}.tar.age'
    path.write_bytes(b'ciphertext')
    return path


@pytest.fixture
def capacity(monkeypatch):
    monkeypatch.setattr(storage.shutil, 'disk_usage', lambda path: SimpleNamespace(total=100 * storage.GIB, free=50 * storage.GIB))


def test_retention_preserves_last_and_unrelated(tmp_path, capacity):
    """
    GIVEN the backup exports case configured with entries and unrelated.
    WHEN entries[0].exists() runs.
    THEN retention preserves last and unrelated.
    """
    entries = [package(tmp_path, day) for day in (1, 2, 3)]
    unrelated = tmp_path / 'customer-file'
    unrelated.write_text('keep')
    other = tmp_path / entries[0].name.replace(IDENTITY, 'another-installation')
    other.write_text('keep')
    p = policy()
    storage.rollover(tmp_path, IDENTITY, p)
    assert not entries[0].exists() and all(path.exists() for path in entries[1:])
    p.update(retention='age', keep=1)
    storage.rollover(tmp_path, IDENTITY, p, now=datetime(2026, 2, 1, tzinfo=timezone.utc))
    assert not entries[1].exists() and entries[2].exists()
    assert unrelated.exists() and other.exists()


def test_space_rollover_never_deletes_last(tmp_path, monkeypatch):
    """
    GIVEN the backup exports case configured with entries and p.
    WHEN pytest.raises() runs.
    THEN space rollover never deletes last.
    """
    entries = [package(tmp_path, day) for day in (1, 2)]
    monkeypatch.setattr(storage.shutil, 'disk_usage', lambda path: SimpleNamespace(total=100 * storage.GIB, free=0))
    p = policy()
    p.update(retention='manual', space_rollover=True)
    with pytest.raises(ValueError, match='Insufficient'):
        storage.rollover(tmp_path, IDENTITY, p, required=storage.GIB)
    assert not entries[0].exists() and entries[1].exists()


def test_manual_and_disabled_space_rollover_preserve_files(tmp_path, capacity):
    """
    GIVEN the backup exports case configured with entries and p.
    WHEN all() runs.
    THEN all() is truthy.
    """
    entries = [package(tmp_path, day) for day in (1, 2, 3)]
    p = policy()
    p.update(retention='manual')
    storage.rollover(tmp_path, IDENTITY, p)
    assert all(path.exists() for path in entries)


def test_links_are_not_owned_packages(tmp_path, capacity):
    """
    GIVEN the backup exports case configured with target and link.
    WHEN link.is_symlink() runs.
    THEN links are not owned packages.
    """
    target = tmp_path / 'customer'
    target.write_text('keep')
    link = tmp_path / f'backup-{IDENTITY}-20260101T020000Z-{"a" * 32}.tar.age'
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip('Host does not permit symlinks')
    package(tmp_path, 2)
    p = policy()
    p['keep'] = 1
    storage.rollover(tmp_path, IDENTITY, p)
    assert link.is_symlink() and target.read_text() == 'keep'


def test_publication_roundtrip_and_no_plaintext_in_export_folder(tmp_path):
    """
    GIVEN the backup exports case configured with source.
    WHEN output.exists() runs.
    THEN output.exists() is false or empty and all() is truthy.
    """
    exports, staging = tmp_path / 'exports', tmp_path / 'staging'
    exports.mkdir(); staging.mkdir()
    source = staging / 'database.tar'
    source.write_bytes(b'private database fixture')
    recipient, identity = backup_package.generate_key()
    output = exports / 'complete.tar.age'
    def check():
        assert not output.exists()
        assert all(path.name.endswith('.partial') for path in exports.iterdir())
    publish_package(output, source, {'backup_type': 'full'}, recipient, tde_key=b'keyring-fixture', check=check)
    assert list(exports.iterdir()) == [output]
    with backup_package.verified(output, identity, directory=staging) as (files, manifest):
        assert (files / 'database.tar').read_bytes() == source.read_bytes()
        assert manifest['metadata']['backup_type'] == 'full'
    with pytest.raises(ValueError):
        publish_package(output, source, {}, recipient, tde_key=b'keyring-fixture')


def test_failed_publication_removes_partial_only(tmp_path):
    """
    GIVEN the backup exports case configured with source and prior.
    WHEN pytest.raises() runs.
    THEN failed publication removes partial only.
    """
    source = tmp_path / 'database.tar'
    source.write_bytes(b'fixture')
    prior = tmp_path / 'previous.age'
    prior.write_text('keep')
    output = tmp_path / 'new.age'
    def full():
        raise ValueError('disk full')
    with pytest.raises(ValueError):
        publish_package(output, source, {}, backup_package.generate_key()[0], tde_key=b'keyring-fixture', check=full)
    assert not output.exists() and not list(tmp_path.glob('*.partial'))
    assert prior.read_text() == 'keep'


def test_schedule_catches_up_once_and_uses_utc():
    """
    GIVEN the backup exports case configured with now.
    WHEN due() runs.
    THEN schedule catches up once and uses utc.
    """
    now = datetime(2026, 11, 11, 4, tzinfo=timezone.utc)
    assert due(policy(), (now - timedelta(days=4)).isoformat(), now)
    assert not due(policy(), now.isoformat(), now)
    assert not due(policy(), now.replace(hour=2).isoformat(), now.replace(hour=1))


@pytest.mark.parametrize('key,value', [('hour','25:00'), ('retention','unknown'), ('keep',0),
    ('reserve_gib',float('nan')), ('reserve_percent',101), ('recipient','AGE-SECRET-KEY-EXAMPLE')])
def test_invalid_policy_rejected(key, value):
    """
    GIVEN backup exports with the supplied key, value cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    raw = dict(recipient=backup_package.generate_key()[0])
    raw[key] = value
    with pytest.raises(ValueError):
        storage.validate_policy(raw)


def manager(tmp_path):
    result = Manager.__new__(Manager)
    result.store = Store(tmp_path / 'state')
    result.root = tmp_path
    result.export_path = str(tmp_path / 'exports')
    result.remote = Mock()
    result.remote.running.return_value = False
    result.export_operation = Mock(return_value={'free_bytes': 50 * storage.GIB})
    result.config = {'stack': 'fixture', 'tde': {'installation_id': IDENTITY}}
    result.busy = threading.Lock()
    result.check_storage = Mock()
    result.email = Mock(return_value=True)
    return result


def test_alerts_deduplicate_and_recover(tmp_path, capacity):
    """
    GIVEN the backup exports case configured with m.
    WHEN m.store.put() runs.
    THEN m.email.call_count equals 1 and m.email.call_count equals 2.
    """
    m = manager(tmp_path)
    m.store.put('policy', policy())
    m.store.put('last_attempt', datetime.now(timezone.utc).isoformat())
    m.store.put('enabled_at', datetime.now(timezone.utc).isoformat())
    m.store.put('last_failure', 'Export failed')
    m.monitor(); m.monitor()
    assert m.email.call_count == 1
    m.store.put('last_failure', '')
    m.monitor()
    assert m.email.call_count == 2
    assert 'recovered' in m.email.call_args.args[0]


def test_disabled_monitor_does_not_schedule(tmp_path):
    """
    GIVEN the backup exports case configured with m.
    WHEN m.store.active() runs.
    THEN disabled monitor does not schedule.
    """
    m = manager(tmp_path)
    m.monitor()
    assert m.store.active() is None
    m.email.assert_not_called()


def test_job_uniqueness_and_private_status(tmp_path):
    """
    GIVEN the backup exports case configured with m.
    WHEN m.store.put() runs.
    THEN ValueError is raised and the expected value is truthy.
    """
    m = manager(tmp_path)
    m.store.enqueue('backup', {})
    with pytest.raises(ValueError):
        m.store.enqueue('backup', {})
    m.store.put('smtp', {'host': 'private-host', 'username': 'private-user'})
    (m.store.root / 'smtp-password').write_text('private-password')
    text = json.dumps(m.status())
    assert 'private-password' not in text and 'private-user' not in text


@pytest.mark.parametrize('filesystem', ['cifs', 'nfs4', 'overlay', 'tmpfs'])
def test_unsupported_storage_rejected(tmp_path, monkeypatch, filesystem):
    """
    GIVEN backup exports with the supplied filesystem cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    monkeypatch.setattr(storage.subprocess, 'run', lambda *a, **kw:
        SimpleNamespace(stdout=json.dumps({'filesystems': [{'fstype': filesystem}]})))
    with pytest.raises(ValueError, match='ext4'):
        storage.inspect(tmp_path.resolve())


@pytest.mark.parametrize('verification_fails', [False, True, 'key-changed'])
def test_engine_exports_from_bound_directory_and_cleans_own_staging(tmp_path, monkeypatch, capacity, verification_fails):
    """
    GIVEN backup exports with the supplied verification fails cases.
    WHEN kwargs.get() runs.
    THEN kwargs.get() is True and the expected value is truthy.
    """
    from scripts.deployment.export_engine import Engine, CONTAINER_ROOT
    import scripts.deployment.export_engine as module
    snapshots = [(b'keyring-fixture', (1, 2)), (b'changed-key', (1, 3))] if verification_fails == 'key-changed' else None
    monkeypatch.setattr(module.tde_recovery, 'capture', Mock(return_value=(b'keyring-fixture', (1, 2)), side_effect=snapshots))
    monkeypatch.setattr(module.tde, 'verify_database', Mock())
    for name in ('.pending',):
        (tmp_path / name).mkdir()
    recipient, identity = backup_package.generate_key()
    p = policy(); p['recipient'] = recipient
    docker = Mock()
    container = 'a' * 64
    calls = []
    def run(*args, **kwargs):
        calls.append(args)
        if 'pg_verifybackup' in args:
            assert kwargs.get('show_stderr') is True
            if verification_fails is True:
                raise module.DeploymentError('pg_verifybackup: error: fixture file size mismatch')
        if args[0] == 'ps':
            return container
        if args[0] == 'inspect':
            return json.dumps([{'Mounts': [{'Type': 'bind', 'Source': str(tmp_path), 'Destination': CONTAINER_ROOT}],
                                'Config': {'Image': 'percona:test'}}])
        if 'stat' in args:
            info = tmp_path.stat()
            return f'{info.st_dev}:{info.st_ino}'
        if 'psql' in args:
            if 'pg_tablespace' in args[-1]: return '0'
            if 'pg_database_size' in args[-1]: return '1024'
            return '18.6'
        return ''
    docker.run.side_effect = run
    docker.inspect.return_value = None
    docker.command.side_effect = lambda args: args
    def process(command, **kwargs):
        work = next(path for path in tmp_path.iterdir() if path.name != '.pending')
        database = work / 'database'; database.mkdir()
        (database / 'PG_VERSION').write_text('18')
        (database / 'pg_tde').mkdir()
        (database / 'pg_tde/wal_keys').write_bytes(b'encrypted WAL metadata')
        assert '--encrypt-wal' in command and '--wal-method=stream' in command
        return SimpleNamespace(poll=lambda: 0, returncode=0)
    monkeypatch.setattr(module.subprocess, 'Popen', process)
    monkeypatch.setattr(module.os, 'chown', lambda *args: None, raising=False)
    records = []
    if verification_fails:
        with pytest.raises(storage.ExportError, match='changed during backup' if verification_fails == 'key-changed' else 'fixture file size mismatch'):
            Engine(docker, {'stack': 'fixture', 'settings': {}}, tmp_path, p, IDENTITY,
                   Mock(), Mock(), records.append).run()
        assert not list((tmp_path / '.pending').iterdir())
        assert records[-1] is None
        return
    result = Engine(docker, {'stack': 'fixture', 'settings': {}}, tmp_path, p, IDENTITY,
                    Mock(), Mock(), records.append).run()
    assert result['tde_recovery_included'] is True
    assert [p.name for p in tmp_path.iterdir()] == ['.pending']
    assert records[0]['container'] == container and records[-1] is None
    with backup_package.verified(tmp_path / '.pending' / result['name'], identity, directory=tmp_path) as (files, manifest):
        assert (files / 'database.tar').is_file()
        assert manifest['metadata']['installation_id'] == IDENTITY


def test_alert_reminder_and_email_failure_do_not_change_success(tmp_path, capacity):
    """
    GIVEN the backup exports case configured with m and now.
    WHEN m.store.put() runs.
    THEN m.email.call_count equals 1 and m.store.get('last_success')['name'] equals
      'good'.
    """
    m = manager(tmp_path)
    now = datetime.now(timezone.utc)
    m.store.put('policy', policy())
    m.store.put('last_attempt', now.isoformat())
    m.store.put('last_success', {'completed_at': now.isoformat(), 'name': 'good'})
    m.store.put('last_failure', 'failed')
    m.store.put('alert', {'signature': 'failed', 'sent_at': (now - timedelta(days=2)).isoformat()})
    m.email.return_value = False
    m.monitor()
    assert m.email.call_count == 1
    assert m.store.get('last_success')['name'] == 'good'
    assert m.store.get('alert')['sent_at'] < now.isoformat()


def test_email_tls_and_secret_not_in_status(tmp_path, monkeypatch):
    """
    GIVEN the backup exports case configured with m and connection.
    WHEN m.email() runs.
    THEN m.email() is truthy and connection.starttls receives the expected call.
    """
    import scripts.deployment.export_manager as module
    m = manager(tmp_path)
    del m.email  # Exercise the real method, not the monitoring fake.
    m.configure_smtp({'host': 'smtp.example.test', 'port': 587, 'mode': 'starttls',
                      'username': 'user', 'password': 'fixture-smtp-password-839', 'sender': 'from@example.test',
                      'recipients': 'to@example.test'})
    connection = Mock()
    connection.__enter__ = Mock(return_value=connection)
    connection.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(module.smtplib, 'SMTP', Mock(return_value=connection))
    assert m.email('Test', 'body')
    connection.starttls.assert_called_once()
    connection.login.assert_called_once_with('user', 'fixture-smtp-password-839')
    assert 'fixture-smtp-password-839' not in json.dumps(m.status())
    connection.send_message.side_effect = RuntimeError('secret transport details')
    assert not m.email('Test', 'body')
    assert 'secret' not in m.store.get('notification_error')


def test_disappeared_mount_is_not_adopted(tmp_path, monkeypatch):
    """
    GIVEN the backup exports case configured with m.
    WHEN m.store.put() runs.
    THEN disappeared mount is not adopted.
    """
    m = manager(tmp_path)
    m.store.put('storage', {'filesystem': {'source': '/dev/backup', 'target': str(tmp_path)}})
    monkeypatch.setattr(storage, 'inspect', lambda path: {'source': '/dev/root', 'target': '/'})
    with pytest.raises(ValueError, match='unavailable or changed'):
        Manager.check_storage(m, True)


@pytest.mark.parametrize('uid,mode', [(1000, 0o711), (0, 0o777)])
def test_writable_or_unowned_backup_root_rejected(tmp_path, monkeypatch, uid, mode):
    """
    GIVEN backup exports with the supplied uid, mode cases.
    WHEN m.store.put() runs.
    THEN ValueError is raised.
    """
    m = manager(tmp_path)
    monkeypatch.setattr(storage, 'inspect', lambda path: {'source': '/dev/backup'})
    m.root = SimpleNamespace(stat=lambda: SimpleNamespace(st_uid=uid, st_mode=mode))
    m.store.put('storage', {'staging_path': str(m.root), 'staging_filesystem': {'source': '/dev/backup'}})
    with pytest.raises(ValueError, match='root-owned'):
        Manager.check_storage(m, True)
