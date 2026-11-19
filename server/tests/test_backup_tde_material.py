"""Recovery keys stay encrypted on disk and bound to their database package."""
import os
import stat
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.deployment import backup_package, tde_recovery as recovery
from scripts.deployment.export_engine import publish_package


def test_nested_key_roundtrip_never_writes_raw_key(tmp_path):
    """
    GIVEN the backup tde material case configured with key and database.
    WHEN path.is_file() runs.
    THEN nested key roundtrip never writes raw key.
    """
    key = b'never-write-this-raw-TDE-keyring-to-staging' * 4
    recipient, identity = backup_package.generate_key()
    database = tmp_path / 'database.tar'
    database.write_bytes(b'database-fixture')
    package = tmp_path / 'backup.age'
    def check():
        for path in tmp_path.rglob('*'):
            if path.is_file():
                assert key not in path.read_bytes()
    publish_package(package, database, {'backup_type': 'full'}, recipient, tde_key=key, check=check)
    with backup_package.verified(package, identity, directory=tmp_path) as (files, manifest):
        check()
        assert recovery.decrypt(files, manifest, identity) == key
        assert manifest['metadata']['external_keys_required'] == ['age identity']
        assert recovery.validate_manifest(manifest)
        with pytest.raises(ValueError, match='could not be decrypted'):
            recovery.decrypt(files, manifest, backup_package.generate_key()[1])
    check()
    assert not list(tmp_path.glob('sealed-key-*'))
    assert not list(tmp_path.glob('recovery-*'))


@pytest.mark.parametrize('damage', ['missing', 'corrupt', 'other-key', 'digest', 'version', 'undeclared'])
def test_invalid_recovery_material_rejected_before_yield(tmp_path, damage):
    """
    GIVEN backup tde material with the supplied damage cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and list() is false or empty.
    """
    recipient, identity = backup_package.generate_key()
    ciphertext, metadata = recovery.seal(b'keyring', recipient)
    if damage == 'corrupt': ciphertext = ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])
    if damage == 'other-key': ciphertext, _ = recovery.seal(b'keyring', backup_package.generate_key()[0])
    if damage == 'digest': metadata['sha256'] = '0' * 64
    if damage == 'version': metadata['version'] = 99
    database, sealed = tmp_path / 'database', tmp_path / 'sealed'
    database.write_bytes(b'fixture'); sealed.write_bytes(ciphertext)
    members = {'database.tar': database}
    if damage != 'missing': members[recovery.MEMBER] = sealed
    details = {'backup_type': 'full'}
    if damage != 'undeclared': details['tde_recovery'] = metadata
    package = tmp_path / 'backup.age'
    backup_package.create(package, members, details, recipient)
    with pytest.raises(ValueError):
        with backup_package.verified(package, identity, directory=tmp_path):
            pytest.fail('Invalid recovery material exposed to restore')
    assert not list(tmp_path.glob('recovery-*'))


def test_legacy_database_package_remains_supported(tmp_path):
    """
    GIVEN the backup tde material case configured with source and package.
    WHEN recovery.validate_manifest() runs.
    THEN legacy database package remains supported.
    """
    recipient, identity = backup_package.generate_key()
    source = tmp_path / 'database'; source.write_bytes(b'legacy')
    package = tmp_path / 'backup.age'
    backup_package.create(package, {'database.tar': source}, {'backup_type': 'full'}, recipient)
    with backup_package.verified(package, identity, directory=tmp_path) as (files, manifest):
        assert not recovery.validate_manifest(manifest)
        assert (files / 'database.tar').read_bytes() == b'legacy'


@pytest.mark.parametrize('problem', [None, 'native-mismatch', 'mount', 'inode', 'permissions', 'changed'])
def test_capture_checks_live_mount_file_and_native(tmp_path, monkeypatch, problem):
    """
    GIVEN backup tde material with the supplied problem cases.
    WHEN recovery.capture() runs.
    THEN ValueError is raised and the expected value equals key.
    """
    key = b'fixture-live-key'
    path = tmp_path / 'tde.keyring'; path.write_bytes(key)
    info = path.stat()
    monkeypatch.setattr(recovery.tde, 'directory', lambda config: tmp_path)
    monkeypatch.setattr(recovery.tde, 'verify_mount', Mock())
    # Simulate Linux-owned file permissions while retaining real file reads.
    stamps = dict(st_dev=info.st_dev, st_ino=info.st_ino, st_size=info.st_size,
                  st_mtime_ns=info.st_mtime_ns, st_uid=26,
                  st_mode=stat.S_IFREG | (0o644 if problem == 'permissions' else 0o600))
    after = dict(stamps)
    if problem == 'changed': after['st_mtime_ns'] += 1
    monkeypatch.setattr(recovery, 'os', SimpleNamespace(open=lambda p, flags: os.open(p, os.O_RDONLY),
        O_RDONLY=0, O_NOFOLLOW=0, fdopen=os.fdopen,
        fstat=Mock(side_effect=[SimpleNamespace(**stamps), SimpleNamespace(**after)])))
    docker = Mock()
    docker.inspect.return_value = {'State': {'Running': True}, 'Mounts': [dict(Type='bind',
        Source='wrong' if problem == 'mount' else str(tmp_path), Destination=recovery.tde.KEY_DIRECTORY, RW=False)]}
    docker.run.return_value = 'wrong' if problem == 'inode' else f'{info.st_dev}:{info.st_ino}'
    monkeypatch.setattr(recovery, 'EncryptionKeys', Mock(return_value=Mock(
        resolve=Mock(return_value=b'wrong' if problem == 'native-mismatch' else key))))
    if problem:
        with pytest.raises(ValueError): recovery.capture(docker, {'tde': {'installation_id': 'id'}}, 'container')
    else:
        assert recovery.capture(docker, {'tde': {'installation_id': 'id'}}, 'container')[0] == key
    assert key.decode() not in str(docker.mock_calls)
