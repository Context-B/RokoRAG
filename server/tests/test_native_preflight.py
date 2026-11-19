import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts.deployment.native_preflight import check, check_gateway
from scripts.deployment.deploy_workflow import DeploymentWorkflow
from shared.native_enrollment import EnrollmentError


class NativePreflightTests(unittest.TestCase):
    def test_registry_gateway_pulls_missing_version_and_reuses_cached_version(self):
        """
        GIVEN the native preflight fixtures used by this case.
        WHEN check_gateway() runs.
        THEN pulls equals the expected value and any() is false.
        """
        for cached in (False, True):
            with self.subTest(cached=cached), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                for filename in ('client.pem', 'key.pem'):
                    (path / filename).write_bytes(b'test credential')
                docker = Mock()
                docker.inspect.side_effect = lambda kind, name: (
                    ({'Id': 'docker-store-id'} if cached else None) if kind == 'image'
                    else {'State': {'Running': True}})
                manifest = {'images': {'native-gateway': {'default': {
                    'reference': 'envoyproxy/envoy:v1.2.3', 'imageId': 'build-store-id'}}}}
                with patch('scripts.deployment.release_artifacts.is_release', return_value=True), \
                     patch('scripts.deployment.release_artifacts.read_manifest', return_value=manifest), \
                     patch('deployment.swarm.native_credentials.gateway_document', return_value=b'config'), \
                     patch('scripts.deployment.native_preflight.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='passed')):
                    check_gateway(Path(__file__).resolve().parents[1], docker,
                                  {'native_pairing': {'identity': {}}}, 'probe', path)
                pulls = [c.args for c in docker.run.call_args_list if c.args[0] == 'pull']
                self.assertEqual(pulls, [] if cached else [('pull', '--platform', 'linux/amd64', 'envoyproxy/envoy:v1.2.3')])
                self.assertFalse(any(c.args[0] == 'image' for c in docker.run.call_args_list))

    def test_gateway_loads_missing_reference_without_requiring_build_image_id(self):
        """
        GIVEN the native preflight fixtures used by this case.
        WHEN check_gateway() runs.
        THEN gateway loads missing reference without requiring build image ID.
        """
        for loaded_id in ('different-store-id', None):
            with self.subTest(loaded_id=loaded_id), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                (path / 'gateway.tar').write_bytes(b'archive')
                template = path / 'deployment/swarm/stack.template.json'
                template.parent.mkdir(parents=True)
                template.write_text('{"services":{"native-gateway":{"image":"envoy:release"}}}')
                for filename in ('client.pem', 'key.pem'):
                    (path / filename).write_bytes(b'test credential')
                docker = Mock()
                docker.inspect.side_effect = [None, {'Id': loaded_id} if loaded_id else None,
                    {'Id': loaded_id}, {'State': {'Running': True}}]
                manifest = {'images': {'native-gateway': {'default': {
                    'reference': 'envoy:release', 'imageId': 'release-id'}}},
                    'imageArchive': {'gateway': {'path': 'gateway.tar', 'sha256': 'verified'}}}
                with patch('scripts.deployment.release_artifacts.is_release', return_value=True), \
                     patch('scripts.deployment.release_artifacts.read_manifest', return_value=manifest), \
                     patch('scripts.deployment.release_artifacts.file_checksum', return_value='verified'), \
                     patch('deployment.swarm.native_credentials.gateway_document', return_value=b'config'), \
                     patch('scripts.deployment.native_preflight.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='passed')):
                    if loaded_id is None:
                        with self.assertRaisesRegex(EnrollmentError, 'reference is missing'):
                            check_gateway(path, docker, {}, 'probe', path)
                    else:
                        check_gateway(path, docker, {'native_pairing': {'identity': {}}}, 'probe', path)
                docker.run.assert_any_call('image', 'load', '--input', str((path / 'gateway.tar').resolve()))
                if loaded_id is None:
                    self.assertEqual(docker.run.call_count, 1)

    def test_partial_bundle_pulls_unbundled_gateway_without_bootstrap_archive(self):
        """
        GIVEN the native preflight fixtures used by this case.
        WHEN check_gateway() runs.
        THEN docker.run receives the expected call and any() is false.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            template = path / 'deployment/swarm/stack.template.json'
            template.parent.mkdir(parents=True)
            template.write_text('{"services":{"native-gateway":{"image":"envoy:release"}}}')
            for filename in ('client.pem', 'key.pem'):
                (path / filename).write_bytes(b'test credential')
            docker = Mock()
            docker.inspect.side_effect = [None, {'State': {'Running': True}}]
            manifest = {'images': {'native-gateway': {'default': {'reference': 'envoy:release'}}},
                        'imageArchive': {'references': ['rokorag-console:test']}}
            with patch('scripts.deployment.release_artifacts.is_release', return_value=True), \
                 patch('scripts.deployment.release_artifacts.read_manifest', return_value=manifest), \
                 patch('deployment.swarm.native_credentials.gateway_document', return_value=b'config'), \
                 patch('scripts.deployment.native_preflight.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='passed')):
                check_gateway(path, docker, {'native_pairing': {'identity': {}}}, 'probe', path)
            docker.run.assert_any_call('pull', '--platform', 'linux/amd64', 'envoy:release')
            self.assertFalse(any(call.args[:2] == ('image', 'load') for call in docker.run.call_args_list))

    def test_gateway_startup_failure_is_not_reported_as_native_dns_failure(self):
        """
        GIVEN the native preflight fixtures used by this case.
        WHEN check_gateway() runs.
        THEN gateway startup failure is not reported as native dns failure.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            for name in ('client.pem', 'key.pem'):
                (path / name).write_text('private credential')
            docker = Mock()
            docker.inspect.side_effect = lambda kind, name: (
                {'Id': 'cached'} if kind == 'image' else
                {'State': {'Running': False, 'Status': 'exited', 'ExitCode': 1}})
            root = Path(__file__).resolve().parents[1]
            with patch('scripts.deployment.release_artifacts.is_release', return_value=False), \
                 patch('deployment.swarm.native_credentials.gateway_document', return_value=b'config'), \
                 patch('scripts.deployment.native_preflight.subprocess.run') as probe:
                with self.assertRaisesRegex(EnrollmentError, 'gateway startup failure'):
                    check_gateway(root, docker, {'native_pairing': {'identity': {}}}, 'probe', path)
                probe.assert_not_called()
            launch = next(c.args for c in docker.run.call_args_list if c.args[0] == 'run')
            self.assertEqual(launch[launch.index('--entrypoint') + 1], '/usr/local/bin/envoy')
            self.assertIn('--cap-drop', launch)
            self.assertEqual(docker.run.call_args_list[-2].args[:2], ('rm', '-f'))
            self.assertEqual(docker.run.call_args_list[-1].args[:2], ('network', 'rm'))

    def test_probe_runs_before_images_and_deployment(self):
        """
        GIVEN the native preflight case configured with steps.
        WHEN steps.index() runs.
        THEN probe runs before images and deployment.
        """
        steps = [step.key for step in DeploymentWorkflow(SimpleNamespace(), Mock()).steps()]
        self.assertLess(steps.index('Native enrollment'), steps.index('Native container connectivity'))
        for name in ('processing choices', 'images', 'resources', 'consumers'):
            self.assertLess(steps.index('Native container connectivity'), steps.index(name))

    def test_network_failure_stops_and_cleans_up_without_leaking_credentials(self):
        """
        GIVEN the native preflight fixtures used by this case.
        WHEN str() runs.
        THEN network failure stops and cleans up without leaking credentials.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / 'deployment/swarm/bin/linux-amd64/secret-entrypoint'
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b'fake executable')
            console = root
            for name in ('key.pem', 'client.pem'):
                (console / name).write_text('private credential')
            docker = Mock()
            docker.inspect.return_value = None
            docker.command.side_effect = lambda command: ['docker', *command]
            config = {'native_pairing': {'identity': {
                'endpoint': 'https://examplehost:7446', 'server_name': 'logical.name', 'root': 'root'}}}
            result = SimpleNamespace(returncode=1, stdout='Host not found: examplehost', stderr='')
            with patch('deployment.swarm.native_credentials.identity_directory', return_value=root), \
                 patch('scripts.deployment.native_preflight.subprocess.run', return_value=result) as run:
                with self.assertRaisesRegex(EnrollmentError, 'Application images have not been loaded'):
                    check(root, docker, config)
            command = run.call_args_list[0].args[0]
            self.assertIn('bridge', command)
            self.assertIn('https://examplehost:7446', command)
            self.assertNotIn('private credential', str(command))
            self.assertEqual(run.call_args_list[-1].args[0][1:3], ['rm', '-f'])
            self.assertEqual(docker.run.call_args.args[:2], ('image', 'import'))
