"""Recovery key handling, package retention and interrupted snapshot repair."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.deployment.backup_recovery import generate_key, prune_packages, resume_databasus, verify_key
from scripts.deployment.backup_store import Store
from scripts.deployment.backup_package import create, checksum


class RecoveryTests(unittest.TestCase):
    def test_key_is_returned_but_never_stored_and_unverified_delivery_can_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            manager = SimpleNamespace(store=store)
            first = generate_key(manager)
            second = generate_key(manager)
            self.assertNotEqual(first['private_key'], second['private_key'])
            self.assertEqual(store.get('recipient'), second['recipient'])
            self.assertNotIn(second['private_key'].encode(), store.path.read_bytes())
            store.put('state', dict(key_verified=True))
            with self.assertRaises(ValueError):
                generate_key(manager)

    def test_interrupted_pause_is_cleared_only_after_healthy_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            store.put('databasus_paused', True)
            docker = Mock()
            manager = SimpleNamespace(store=store, docker=docker, config=dict(stack='fixture'))
            with patch('scripts.deployment.backup_recovery.operations.wait_services', side_effect=ValueError('not ready')):
                with self.assertRaises(ValueError):
                    resume_databasus(manager)
            self.assertTrue(store.get('databasus_paused'))
            with patch('scripts.deployment.backup_recovery.operations.wait_services'):
                resume_databasus(manager)
            self.assertFalse(store.get('databasus_paused'))
            docker.run.assert_called_with('service', 'scale', 'fixture_databasus=1')

    def test_retention_preserves_seven_daily_packages_and_latest(self):
        names = [f'package-202611{day:02d}T020000Z-' + 'a' * 32 + '.tar.age' for day in range(10, 0, -1)]
        latest = 'package-20261110T030000Z-' + 'b' * 32 + '.tar.age'
        remote = Mock()
        remote.list_packages.return_value = [dict(name=name) for name in [latest, *names]]
        prune_packages(remote, latest)
        deleted = {call.args[0] for call in remote.delete.call_args_list}
        self.assertNotIn(latest, deleted)
        self.assertEqual(deleted, {names[0], *names[7:]})

    def test_key_verification_decrypts_remote_package_without_retaining_identity(self):
        import shutil
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(root / 'state')
            manager = SimpleNamespace(store=store, config=dict(stack='fixture'))
            key = generate_key(manager)
            source = root / 'source'
            source.write_bytes(b'fixture state')
            package = root / 'package.age'
            create(package, {'state': source}, dict(installation='fixture'), key['recipient'])
            remote = Mock()
            remote.download.side_effect = lambda name, path: shutil.copyfile(package, path)
            manager.remote = lambda storage: remote
            store.put('configuration', dict(storage={}))
            store.put('state', dict(package=dict(name='package.age', sha256=checksum(package))))
            self.assertTrue(verify_key(manager, key['private_key'])['verified'])
            self.assertTrue(store.get('state')['key_verified'])
            self.assertNotIn(key['private_key'].encode(), store.path.read_bytes())
