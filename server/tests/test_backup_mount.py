"""Remote mount identity and container-start guard contracts."""
import json
import os
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.deployment import backup_mount
from scripts.deployment.backup_manager import Manager
from scripts.deployment import docker_operations as operations
from tests.test_swarm_deploy import configuration


class MountTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'posix', 'Mounted backup I/O requires Linux directory descriptors')
    def test_package_upload_is_atomic_without_hardlinks_and_preserves_existing_files(self):
        """
        GIVEN the backup mount fixtures used by this case.
        WHEN remote.upload() runs.
        THEN package upload is atomic without hardlinks and preserves existing files.
        """
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'source'
            source.write_bytes(b'encrypted recovery package')
            destination = root / 'remote'
            destination.mkdir()

            @contextmanager
            def namespace():
                fd = os.open(destination, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    yield fd
                finally:
                    os.close(fd)

            remote = backup_mount.Mounted(dict(stack='fixture'), {})
            with patch.object(remote, 'namespace', namespace), patch.object(os, 'link', side_effect=AssertionError('Hard links unavailable')):
                remote.upload(source, 'package.age')
                self.assertEqual((destination / 'package.age').read_bytes(), source.read_bytes())
                source.write_bytes(b'replacement')
                with self.assertRaises(FileExistsError):
                    remote.upload(source, 'package.age')
                self.assertEqual((destination / 'package.age').read_bytes(), b'encrypted recovery package')
                self.assertEqual([item.name for item in destination.iterdir()], ['package.age'])

    def test_requires_an_exact_writable_remote_mount(self):
        """
        GIVEN the backup mount case configured with path.
        WHEN backup_mount.mount_record() runs.
        THEN backup_mount.mount_record() equals dict() and ValueError is raised.
        """
        path = '/var/lib/rokorag/installations/test/backup-storage'
        for fs, source in [('nfs4', 'nas:/backups'), ('cifs', '//nas/backups'), ('fuse.sshfs', 'backup@nas:/backups')]:
            line = f'51 23 0:40 / {path} rw,relatime - {fs} {source} rw\n'
            self.assertEqual(backup_mount.mount_record(line, path, '51'), dict(filesystem=fs, source=source))
            with self.assertRaises(ValueError):
                backup_mount.mount_record(line, path, '52')
            with self.assertRaises(ValueError):
                backup_mount.mount_record(line.replace('rw,relatime', 'ro,relatime'), path)
        for fs in ('ext4', 'tmpfs', 'overlay', 'xfs'):
            with self.assertRaises(ValueError):
                backup_mount.mount_record(f'51 23 0:40 / {path} rw - {fs} /dev/sda rw', path)
        with self.assertRaises(ValueError):
            backup_mount.mount_record('51 23 0:40 / / rw - nfs4 nas:/ rw', path)

    def test_mountinfo_escaping(self):
        """
        GIVEN the backup mount fixtures used by this case.
        WHEN backup_mount.mount_record() runs.
        THEN record['source'] equals '//nas/backup share'.
        """
        record = backup_mount.mount_record('51 23 0:40 / /backup\\040share rw - cifs //nas/backup\\040share rw', '/backup share')
        self.assertEqual(record['source'], '//nas/backup share')

    def test_retired_mount_profile_does_not_enable_databasus(self):
        """
        GIVEN the backup mount fixtures used by this case.
        WHEN operations.render() runs.
        THEN retired mount profile does not enable databasus.
        """
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory) / 'mount.json'
            profile.write_text(json.dumps(dict(filesystem='nfs4', source='nas:/backups')))
            config = configuration()
            with patch.object(backup_mount, 'profile_path', return_value=profile):
                stack, _, assets = operations.render(config)
            self.assertNotIn('databasus', stack['services'])
            self.assertNotIn(b'backup-mount-guard', b''.join(assets.values()))

    def test_missing_profile_does_not_change_databasus_startup(self):
        """
        GIVEN the backup mount fixtures used by this case.
        WHEN operations.render() runs.
        THEN missing profile does not change databasus startup.
        """
        with tempfile.TemporaryDirectory() as directory, patch.object(backup_mount, 'profile_path', return_value=Path(directory) / 'missing'):
            stack, _, _ = operations.render(configuration())
            self.assertNotIn('databasus', stack['services'])

    def test_configuration_rejects_direct_sftp_and_browser_mount_paths(self):
        """
        GIVEN the backup mount case configured with base.
        WHEN Manager.validate_configuration() runs.
        THEN configuration rejects direct sftp and browser mount paths.
        """
        base = dict(notifier=dict(type='WEBHOOK', webhookUrl='https://notify.example.com'), storage=dict(type='SFTP'))
        with self.assertRaisesRegex(ValueError, 'Direct SFTP'):
            Manager.validate_configuration(base)
        base['storage'] = dict(type='MOUNTED', path='/etc', identity=dict(source='arbitrary'))
        self.assertEqual(Manager.validate_configuration(base)['storage'], {'type': 'MOUNTED'})
