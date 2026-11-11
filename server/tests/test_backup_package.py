"""Recovery encryption must reject wrong keys, corruption and oversized input."""
from pathlib import Path
import tempfile
import unittest

from scripts.deployment.backup_package import create, generate_key, verified


class PackageTests(unittest.TestCase):
    def test_package_roundtrip_and_private_work_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            source.write_bytes(b'private recovery state')
            recipient, identity = generate_key()
            package = root / 'package.age'
            create(package, {'state/private.json': source}, {'image': 'pinned'}, recipient)
            self.assertNotIn(b'private recovery state', package.read_bytes())
            with verified(package, identity, directory=root) as (restored, manifest):
                self.assertEqual((restored / 'state/private.json').read_bytes(), source.read_bytes())
                self.assertEqual(manifest['metadata']['image'], 'pinned')
            self.assertFalse(restored.exists())
            self.assertFalse(any(path.name.startswith('recovery-') for path in root.iterdir()))

    def test_wrong_key_and_modified_ciphertext_never_yield_plaintext(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            source.write_bytes(b'private')
            recipient, identity = generate_key()
            package = root / 'package.age'
            create(package, {'state': source}, {}, recipient)
            with self.assertRaises(ValueError):
                with verified(package, generate_key()[1], directory=root):
                    self.fail('Wrong key accepted')
            data = bytearray(package.read_bytes())
            data[-10] ^= 1
            package.write_bytes(data)
            with self.assertRaises(ValueError):
                with verified(package, identity, directory=root):
                    self.fail('Tampered package accepted')
            self.assertFalse(any(path.name.startswith('recovery-') for path in root.iterdir()))

    def test_no_overwrite_or_archive_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            source.write_bytes(b'private')
            recipient, _ = generate_key()
            for name in ('../outside', '/absolute', 'a/../b', 'manifest.json', 'C:/file'):
                with self.assertRaises(ValueError):
                    create(root / 'package.age', {name: source}, {}, recipient)
            with self.assertRaises(FileExistsError):
                create(source, {'state': source}, {}, recipient)
            self.assertEqual(source.read_bytes(), b'private')

    def test_decryption_has_disk_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            source.write_bytes(b'a' * 50000)
            recipient, identity = generate_key()
            package = root / 'package.age'
            create(package, {'state': source}, {}, recipient)
            with self.assertRaises(ValueError):
                with verified(package, identity, directory=root, max_bytes=100):
                    self.fail('Disk budget ignored')
            self.assertFalse(any(path.name.startswith('recovery-') for path in root.iterdir()))
