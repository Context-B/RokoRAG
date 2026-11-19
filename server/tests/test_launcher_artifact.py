import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from scripts.deployment.launcher_artifact import load_launcher
from scripts.deployment import docker_operations as operations


class LauncherArtifactTests(unittest.TestCase):
    def test_validation_and_tampering(self):
        """
        GIVEN the launcher artifact fixtures used by this case.
        WHEN load_launcher() runs.
        THEN load_launcher() equals (binary, checksum) and ValueError is raised.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'deployment/swarm/bin/linux-amd64'
            target.mkdir(parents=True)
            source = root / 'deployment/swarm/secret-entrypoint.go'
            source.write_bytes(b'source')
            binary = b'\x7fELF\x02\x01' + b'\x00' * 12 + b'\x3e\x00'
            checksum = hashlib.sha256(binary).hexdigest()
            manifest = {'version': 1, 'platform': 'linux/amd64', 'sha256': checksum,
                        'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest()}
            (target / 'secret-entrypoint').write_bytes(binary)
            (target / 'manifest.json').write_text(json.dumps(manifest))
            self.assertEqual(load_launcher(root), (binary, checksum))
            for broken in (b'corrupt', binary[:-2] + b'\xb7\x00'):
                (target / 'secret-entrypoint').write_bytes(broken)
                with self.assertRaisesRegex(ValueError, 'never compiles or downloads'):
                    load_launcher(root)
            (target / 'secret-entrypoint').write_bytes(binary)
            source.write_bytes(b'changed source')
            with self.assertRaises(ValueError):
                load_launcher(root)

    def test_absent_artifact_fails_closed(self):
        """
        GIVEN the launcher artifact fixtures used by this case.
        WHEN load_launcher() runs.
        THEN absent artifact fails closed.
        """
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, 'complete verified RokoRAG release bundle'):
                load_launcher(Path(directory))

    def test_old_local_cache_cannot_bypass_verification(self):
        """
        GIVEN the launcher artifact fixtures used by this case.
        WHEN operations.build_images() runs.
        THEN old local cache cannot bypass verification.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / '.local/swarm/build'
            cache.mkdir(parents=True)
            (cache / 'secret-entrypoint').write_bytes(b'old cached executable')
            docker = Mock()
            with patch.object(operations, 'ROOT', root), patch.object(operations.subprocess, 'run') as process:
                with self.assertRaisesRegex(operations.DeploymentError, 'Missing or invalid'):
                    operations.build_images(docker, {}, {'services': {'test': {
                        'environment': {'ROKORAG_SECRET_ENV': '{}'}}}}, {})
                process.assert_not_called()
                docker.run.assert_not_called()
