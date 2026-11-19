"""Storage paths, setup enrollment and encrypted remote publication boundaries."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.deployment import export_storage as storage, export_delivery as delivery
from scripts.deployment.export_manager import Manager
from scripts.deployment.backup_package import checksum
from scripts.setup.backup_storage import prepare
from tests.test_backup_exports import manager, policy, IDENTITY


@pytest.mark.parametrize('staging,exports', [('/srv/staging','/mnt/company/exports'),
    ('/backup/local','/backup/remote')])
def test_custom_paths(staging, exports):
    """
    GIVEN export delivery with the supplied staging, exports cases.
    WHEN storage.paths() runs.
    THEN the expected value equals exports.
    """
    assert storage.paths({'stack': 'fixture', 'backup_storage': {
        'staging_path': staging, 'export_path': exports}})['export_path'] == exports


@pytest.mark.parametrize('staging,exports', [('/tmp/a','/tmp/a/b'), ('/etc/backup','/mnt/exports'),
    ('relative','/mnt/exports'), ('/var/lib/docker/backup','/mnt/exports'), ('/tmp/a/../b','/mnt/exports')])
def test_invalid_paths(staging, exports):
    """
    GIVEN export delivery with the supplied staging, exports cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    with pytest.raises(ValueError):
        storage.validate_paths(dict(staging_path=staging, export_path=exports))


def test_setup_saves_custom_paths_without_enabling(tmp_path):
    """
    GIVEN the export delivery fixtures used by this case.
    WHEN prepare() runs.
    THEN setup saves custom paths without enabling.
    """
    settings = tmp_path / 'settings.json'
    settings.write_text(json.dumps({'stack': 'fixture', 'settings': {}}))
    prepare(settings, prompt=Mock(side_effect=['/srv/local', '/mnt/share/backup']))
    document = json.loads(settings.read_text())
    assert document['backup_storage'] == {'staging_path': '/srv/local', 'export_path': '/mnt/share/backup'}
    prompt = Mock(return_value='n')
    prepare(settings, prompt=prompt)
    assert json.loads(settings.read_text()) == document
    prepare(settings, unattended=True, prompt=Mock(side_effect=AssertionError('Must not prompt')))
    assert 'enabled' not in settings.read_text()


@pytest.fixture
def destination(tmp_path, monkeypatch):
    folder = tmp_path / 'exports'; folder.mkdir()
    source = tmp_path / 'package.age'; source.write_bytes(b'encrypted-package-fixture' * 100)
    filesystem = {'source': '//server/share', 'target': str(folder), 'fstype': 'cifs', 'uuid': None}
    monkeypatch.setattr(storage, 'inspect', lambda *a, **kw: filesystem)
    monkeypatch.setattr(storage, 'require_space', lambda *a, **kw: None)
    monkeypatch.setattr(delivery, 'sync_directory', lambda path: None)
    payload = dict(action='deliver', path=str(folder), expected=filesystem, source=str(source),
        name=f'backup-{IDENTITY}-20261111T020000Z-{"a" * 32}.tar.age', sha256=checksum(source),
        size=source.stat().st_size, installation_id=IDENTITY, policy=policy())
    return folder, source, payload


def test_delivery_verifies_and_reconciles_completed_file(destination):
    """
    GIVEN the export delivery fixtures used by this case.
    WHEN delivery.operation() runs.
    THEN delivery.operation(payload)['delivered'] is truthy and (folder /
      payload['name']).read_bytes() equals source.read_bytes().
    """
    folder, source, payload = destination
    assert delivery.operation(payload)['delivered']
    assert (folder / payload['name']).read_bytes() == source.read_bytes()
    assert source.exists()  # Only the manager removes the acknowledged local package.
    assert delivery.operation(payload)['delivered']
    assert len(list(folder.iterdir())) == 1


def test_wrong_checksum_never_publishes(destination):
    """
    GIVEN the export delivery fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and not list(folder.iterdir()) and source.exists() is
      truthy.
    """
    folder, source, payload = destination
    payload['sha256'] = '0' * 64
    with pytest.raises(ValueError, match='checksum'):
        delivery.operation(payload)
    assert not list(folder.iterdir()) and source.exists()


def test_missing_mount_never_falls_back(destination, monkeypatch):
    """
    GIVEN the export delivery fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and list() is false or empty.
    """
    folder, source, payload = destination
    monkeypatch.setattr(storage, 'inspect', lambda *a, **kw: {'source': '/dev/root', 'fstype': 'ext4'})
    with pytest.raises(ValueError, match='fallback'):
        delivery.operation(payload)
    assert not list(folder.iterdir())


def test_conflicting_completed_file_preserved(destination):
    """
    GIVEN the export delivery case configured with final.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and final.read_bytes() equals b'other backup'.
    """
    folder, source, payload = destination
    final = folder / payload['name']; final.write_bytes(b'other backup')
    with pytest.raises(ValueError, match='conflicting'):
        delivery.operation(payload)
    assert final.read_bytes() == b'other backup'


def test_interrupted_copy_restarts_from_local_package(destination):
    """
    GIVEN the export delivery fixtures used by this case.
    WHEN delivery.operation() runs.
    THEN delivery.operation(payload)['delivered'] is truthy and checksum() equals
      checksum().
    """
    folder, source, payload = destination
    (folder / ('.' + payload['name'] + '.partial')).write_bytes(b'incomplete')
    assert delivery.operation(payload)['delivered']
    assert checksum(folder / payload['name']) == checksum(source)


def test_failed_delivery_preserves_local_and_blocks_new_backups(tmp_path, monkeypatch):
    """
    GIVEN the export delivery case configured with m and local.
    WHEN m.store.get() runs.
    THEN failed delivery preserves local and blocks new backups.
    """
    monkeypatch.setattr('scripts.deployment.export_manager.record_audit', Mock())
    m = manager(tmp_path)
    local = tmp_path / '.pending'; local.mkdir()
    source = local / 'package.tar.age'; source.write_bytes(b'ciphertext')
    job = m.store.enqueue('backup', {})
    pending = dict(job_id=job, name=source.name, size=10, sha256=checksum(source), installation_id=IDENTITY)
    m.store.put('pending_delivery', pending)
    m.store.put('policy', policy())
    m.export_operation.side_effect = storage.ExportError('remote unavailable')
    m.deliver_pending(pending)
    assert source.exists() and m.store.get('pending_delivery') == pending
    assert m.store.latest()['stage'] == 'delivery' and m.store.latest()['state'] == 'failed'
    with pytest.raises(ValueError):
        m.operation('backup', {})
    m.export_operation.side_effect = None
    m.export_operation.return_value = {'delivered': True}
    m.deliver_pending(pending)
    assert not source.exists() and m.store.get('pending_delivery') is None


def test_remote_timeout_preserves_worker_record_and_prevents_overlap(tmp_path, monkeypatch):
    """
    GIVEN the export delivery case configured with m and worker.
    WHEN pytest.raises() runs.
    THEN remote timeout preserves worker record and prevents overlap.
    """
    import subprocess
    from scripts.deployment.export_remote import Remote
    m = manager(tmp_path)
    worker = Mock(pid=42)
    worker.communicate.side_effect = subprocess.TimeoutExpired('fixture', 1)
    worker.poll.return_value = None
    popen = Mock(return_value=worker)
    monkeypatch.setattr(subprocess, 'Popen', popen)
    remote = Remote(m.store)
    with pytest.raises(ValueError, match='timed out'):
        remote.call({'action': 'status'}, timeout=0.01)
    with pytest.raises(ValueError, match='blocked'):
        remote.call({'action': 'status'})
    assert popen.call_count == 1
    assert remote.running()


def test_enrollment_is_idempotent_and_policy_is_preserved(tmp_path, monkeypatch):
    """
    GIVEN the export delivery case configured with m and filesystem.
    WHEN m.store.put() runs.
    THEN enrollment is idempotent and policy is preserved.
    """
    m = manager(tmp_path)
    m.root = tmp_path / 'staging'
    m.export_path = str(tmp_path / 'exports')
    Path(m.export_path).mkdir()
    filesystem = {'source': '/dev/local', 'target': '/', 'fstype': 'ext4'}
    monkeypatch.setattr(storage, 'inspect', lambda *a, **kw: filesystem)
    monkeypatch.setattr(os, 'chown', lambda *args: None, raising=False)
    m.remote.call.return_value = {'filesystem': filesystem, 'free_bytes': 123}
    saved = policy(); m.store.put('policy', saved)
    assert m.provision_storage()
    assert m.provision_storage()
    assert m.store.get('policy') == saved and m.storage_ready()
    m.remote.call.side_effect = storage.ExportError('Remote mount unavailable')
    assert m.provision_storage()  # Local staging still usable; application can deploy.
    assert not m.storage_ready()
    assert 'Remote mount' in m.status()['storage_error']


def test_unsuitable_staging_does_not_raise_or_change_policy(tmp_path, monkeypatch):
    """
    GIVEN the export delivery case configured with m.
    WHEN m.store.put() runs.
    THEN unsuitable staging does not raise or change policy.
    """
    m = manager(tmp_path)
    m.store.put('policy', policy())
    monkeypatch.setattr(storage, 'inspect', Mock(side_effect=storage.ExportError('Not a local filesystem')))
    assert m.provision_storage() is False
    assert m.store.get('policy')['enabled'] is True
    assert not m.storage_ready()


def test_unrecorded_pending_package_blocks_new_database_backup(tmp_path):
    """
    GIVEN the export delivery case configured with pending and orphan.
    WHEN pytest.raises() runs.
    THEN unrecorded pending package blocks new database backup.
    """
    from scripts.deployment.export_engine import Engine
    pending = tmp_path / '.pending'; pending.mkdir()
    orphan = pending / 'interrupted.tar.age'; orphan.write_bytes(b'ciphertext')
    docker = Mock()
    with pytest.raises(storage.ExportError, match='require recovery'):
        Engine(docker, {}, tmp_path, policy(), IDENTITY, Mock(), Mock()).run()
    docker.run.assert_not_called()
    assert orphan.read_bytes() == b'ciphertext'


def test_backup_readiness_and_duplicate_start(tmp_path, monkeypatch):
    """
    GIVEN the export delivery case configured with m.
    WHEN m.store.put() runs.
    THEN m.status()['can_backup'] is false or empty and m.status()['can_backup'] is
      truthy.
    """
    monkeypatch.setattr('scripts.deployment.export_manager.record_audit', Mock())
    from scripts.deployment.backup_store import timestamp
    m = manager(tmp_path)
    assert not m.status()['can_backup']
    m.store.put('policy', policy())
    m.store.put('storage_health', dict(ready=True, checked_at=timestamp()))
    assert m.status()['can_backup']
    m.operation('backup', {})
    assert not m.status()['can_backup']
    with pytest.raises(ValueError):
        m.operation('backup', {})


def test_cancel_targets_current_job_and_prevents_queued_work(tmp_path):
    """
    GIVEN the export delivery case configured with m and identity.
    WHEN pytest.raises() runs.
    THEN cancel targets current job and prevents queued work.
    """
    m = manager(tmp_path)
    identity = m.store.enqueue('backup', {})
    with pytest.raises(ValueError):
        m.operation('cancel-backup', {'job_id': 'stale'})
    m.operation('cancel-backup', {'job_id': identity})
    assert m.status()['cancellation_requested']
    m.run_pending()
    assert m.store.latest()['stage'] == 'cancelled'
    assert m.store.active() is None


def test_active_delivery_cannot_be_cancelled_as_local_work(tmp_path):
    """
    GIVEN the export delivery case configured with m and identity.
    WHEN m.status() runs.
    THEN active delivery cannot be cancelled as local work.
    """
    m = manager(tmp_path)
    identity = m.store.enqueue('backup', {})
    m.store.progress(identity, 'delivery', 'Delivering')
    assert not m.status()['can_cancel']
    with pytest.raises(ValueError):
        m.operation('cancel-backup', {'job_id': identity})


@pytest.mark.parametrize('variable,expected_type', [('ROKORAG_TEST_CIFS_EXPORT', 'cifs'), ('ROKORAG_TEST_NFS_EXPORT', 'nfs')])
def test_actual_remote_share_contract(tmp_path, variable, expected_type):
    """
    GIVEN export delivery with the supplied variable, expected type cases.
    WHEN root.iterdir() runs.
    THEN list() is false or empty and info['fstype'].startswith() is truthy.
    """
    location = os.environ.get(variable)
    if not location:
        pytest.skip('Provide a dedicated empty administrator-mounted test share directory')
    root = Path(location)
    assert not list(root.iterdir()), 'Use an empty dedicated test directory, never production exports'
    info = storage.inspect(root, remote=True)
    assert info['fstype'].startswith(expected_type)
    result = delivery.operation(dict(action='probe', path=str(root), expected=info))
    assert result['free_bytes'] > 0
    assert not list(root.iterdir())
    source = tmp_path / 'encrypted-fixture'; source.write_bytes(os.urandom(1024 * 1024))
    name = f'backup-{IDENTITY}-20261111T020000Z-{"b" * 32}.tar.age'
    try:
        assert delivery.operation(dict(action='deliver', path=str(root), expected=info,
            source=str(source), name=name, size=source.stat().st_size, sha256=checksum(source),
            installation_id=IDENTITY, policy=policy()))['delivered']
        assert checksum(root / name) == checksum(source)
    finally:
        (root / name).unlink(missing_ok=True)
