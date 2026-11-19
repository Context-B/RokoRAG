# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from scripts import deploy as command_line
from scripts import installer
from tests.test_native_identity import make_identity


class InstallerTests(unittest.TestCase):
    def setUp(self):
        prerequisites = patch('scripts.deployment.windows_prerequisites.diagnose', return_value=[])
        prerequisites.start()
        self.addCleanup(prerequisites.stop)
        readiness = patch('deployment.swarm.readiness.ensure_swarm')
        self.readiness = readiness.start()
        self.addCleanup(readiness.stop)
        settings = patch.object(installer.swarm, 'read_settings', return_value={
            'docker_context': 'test', 'stack': 'test', 'native_agent': False})
        settings.start()
        self.addCleanup(settings.stop)
        connection = patch('deployment.swarm.docker_target.ensure_connection', side_effect=lambda path, config: config)
        connection.start()
        self.addCleanup(connection.stop)
    @classmethod
    def setUpClass(cls):
        cls.identity, _ = make_identity()



    def test_native_capabilities_require_compatible_protocol_and_registration(self):
        """
        GIVEN the installer case configured with supported and cases.
        WHEN installer.check_native_capabilities() runs.
        THEN '1.0.0+abc123' appears in installer.check_native_capabilities() and
          args[0].full_url equals the expected text.
        """
        supported = {'agent': 'rokorag-native-agent', 'release': '1.0.0+abc123',
                     'protocol_version': 3, 'capabilities': ['pairing-v3']}
        cases = [
            (supported, None),
            ({**supported, 'protocol_version': 1}, 'incompatible deployment protocol'),
            ({**supported, 'capabilities': []}, 'pairing-v3 is unavailable'),
            ({**supported, 'protocol_version': True}, 'invalid deployment capability metadata'),
            ({**supported, 'agent': 'another-service'}, 'invalid deployment capability metadata'),
            ({**supported, 'release': 'bad\nrelease'}, 'invalid deployment capability metadata'),
            ({**supported, 'capabilities': 'pairing-v3'}, 'invalid deployment capability metadata'),
            ([], 'invalid deployment capability metadata'),
        ]
        for metadata, error in cases:
            with self.subTest(metadata=metadata), patch.object(installer, 'build_opener') as factory:
                response = factory.return_value.open.return_value.__enter__.return_value
                response.status = 200
                response.read.return_value = json.dumps(metadata).encode()
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        installer.check_native_capabilities('https://localhost:7443', self.identity)
                else:
                    self.assertIn('1.0.0+abc123', installer.check_native_capabilities('https://localhost:7443', self.identity))
                args, kwargs = factory.return_value.open.call_args
                self.assertEqual(args[0].full_url, 'https://localhost:7443/management/deployment/capabilities')
                self.assertEqual(kwargs['timeout'], 5)

    def test_native_capabilities_reject_invalid_or_oversized_responses(self):
        """
        GIVEN the installer fixtures used by this case.
        WHEN installer.check_native_capabilities() runs.
        THEN ValueError is raised.
        """
        for body in [b'not json', b'\xff', b'x' * 16385]:
            with self.subTest(body_length=len(body)), patch.object(installer, 'build_opener') as factory:
                response = factory.return_value.open.return_value.__enter__.return_value
                response.status = 200
                response.read.return_value = body
                with self.assertRaises(ValueError):
                    installer.check_native_capabilities('https://localhost:7443', self.identity)

    def test_native_capabilities_explain_missing_endpoint(self):
        """
        GIVEN the installer fixtures used by this case.
        WHEN installer.check_native_capabilities() runs.
        THEN the assertions verify native capabilities explain missing endpoint.
        """
        with patch.object(installer, 'build_opener') as factory:
            factory.return_value.open.side_effect = installer.HTTPError('https://localhost', 404, 'missing', {}, None)
            with self.assertRaisesRegex(ValueError, 'Update/restart.*management/deployment/capabilities'):
                installer.check_native_capabilities('https://localhost:7443', self.identity)

    def test_credential_dialog_capability_controls_uri_registration(self):
        """
        GIVEN the installer case configured with metadata.
        WHEN native_supports_credential_authorization() runs.
        THEN native_supports_credential_authorization() is true and
          native_supports_credential_authorization() is false.
        """
        metadata = {'protocol_version': 3, 'capabilities': ['credential-authorization-v1']}
        with patch.object(installer, '_read_native_management', return_value=json.dumps(metadata).encode()):
            self.assertTrue(installer.native_supports_credential_authorization(
                'https://localhost:7443', self.identity))
        metadata['capabilities'] = ['pairing-v3']
        with patch.object(installer, '_read_native_management', return_value=json.dumps(metadata).encode()):
            self.assertFalse(installer.native_supports_credential_authorization(
                'https://localhost:7443', self.identity))

    def test_uri_handler_quotes_the_exact_native_executable_and_uri(self):
        """
        GIVEN the installer case configured with registry and executable.
        WHEN executable.resolve() runs.
        THEN the expected value appears in values.
        """
        registry = MagicMock()
        registry.HKEY_CURRENT_USER = object()
        registry.REG_SZ = 1
        registry.CreateKey.return_value.__enter__.return_value = registry.key
        executable = Path('C:/Program Files/RokoRAG/RokoRAG.Agent.Host.exe')
        with patch.object(installer, 'os', SimpleNamespace(name='nt')), patch.dict('sys.modules', {'winreg': registry}):
            installer.register_native_uri_handler(executable)
        values = [call.args[-1] for call in registry.SetValueEx.call_args_list]
        self.assertIn(f'"{executable.resolve()}" --credential-authorization-uri "%1"', values)

    def test_prerequisite_six_uses_live_capability_result(self):
        """
        GIVEN the installer case configured with config path and native app.
        WHEN installer.preflight() runs.
        THEN prerequisite six uses live capability result.
        """
        config_path = Path('settings/development.json')
        native_app = Path(__file__)
        for failure in [None, ValueError('pairing-v3 is unavailable')]:
            with self.subTest(failure=failure):
                output = io.StringIO()
                with patch.object(installer, 'os', SimpleNamespace(name='nt')), patch.object(installer, 'writable_directory'), patch.object(installer, 'discover_native', return_value={}), patch.object(installer, 'discover_identity', return_value=self.identity), patch.object(installer, 'check_native_health'), patch.object(installer, 'check_native_capabilities', return_value='Native Agent compatible.', side_effect=failure) as capabilities, contextlib.redirect_stdout(output):
                    blockers = installer.preflight(installer.Installation('two-machine', 'native'), config_path, native_app, 'https://localhost:7555')
                capabilities.assert_called_once_with('https://localhost:7555', self.identity)
                expected = 'BLOCKED: pairing-v3 is unavailable' if failure else 'Native Agent compatible.'
                self.assertIn(f'6. {expected}', output.getvalue())
                self.assertEqual('pairing-v3 is unavailable' in blockers, failure is not None)

    def test_development_runtime_reports_actual_process_account(self):
        """
        GIVEN the installer case configured with config path and native app.
        WHEN output.getvalue() runs.
        THEN development runtime reports actual process account.
        """
        config_path = Path('settings/development.json')
        native_app = Path(__file__)
        for account, expected in [('DOMAIN\\agent-user', 'DOMAIN\\agent-user'),
                                  (None, 'unknown (process owner unavailable)')]:
            with self.subTest(account=account):
                output = io.StringIO()
                with patch.object(installer, 'os', SimpleNamespace(name='nt')), patch.object(installer, 'writable_directory'), patch.object(installer, 'discover_native', return_value={'process_account': account, 'service_account': 'different-service-user'}), patch.object(installer, 'discover_identity', return_value=self.identity), patch.object(installer, 'check_native_health'), patch.object(installer, 'check_native_capabilities', return_value='Native Agent compatible.'), contextlib.redirect_stdout(output):
                    installer.preflight(installer.Installation('two-machine', 'native'), config_path, native_app)
                self.assertIn(f'Native runtime: development process (file access inherited from account: {expected}).', output.getvalue())
                self.assertNotIn('permissions belong to its launching account', output.getvalue())
                self.assertNotIn('different-service-user', output.getvalue())

    def test_windows_service_reports_runtime_account_without_requiring_elevation(self):
        """
        GIVEN the installer case configured with executable and discovered.
        WHEN installer.Installation() runs.
        THEN Windows service reports runtime account without requiring elevation.
        """
        output = io.StringIO()
        executable = Path(__file__)
        discovered = {'process_account': 'DOMAIN\\rokorag-service',
                      'service_account': 'DOMAIN\\configured-service'}
        with patch.object(installer, 'os', SimpleNamespace(name='nt')), \
                patch.object(installer, 'writable_directory'), \
                patch.object(installer, 'discover_native', return_value=discovered), \
                patch.object(installer, 'discover_identity', return_value=self.identity), \
                patch.object(installer, 'check_native_health'), \
                patch.object(installer, 'check_native_capabilities', return_value='Native Agent compatible.'), \
                patch.object(installer, 'check_native_storage') as storage, \
                contextlib.redirect_stdout(output):
            blockers = installer.preflight(
                installer.Installation('two-machine', 'native', 'windows-service'),
                Path('settings/development.json'), executable)
        self.assertEqual([], blockers)
        storage.assert_not_called()
        self.assertIn('Native runtime: Windows service (file access inherited from account: DOMAIN\\rokorag-service).',
                      output.getvalue())
        self.assertIn('source access will use the Windows service account', output.getvalue())
        self.assertNotIn('elevated', output.getvalue().lower())

    def test_unverified_local_identity_blocks_health_and_capability_requests(self):
        """
        GIVEN the installer case configured with executable.
        WHEN installer.preflight() runs.
        THEN unverified local identity blocks health and capability requests.
        """
        output = io.StringIO()
        executable = Path(__file__)
        with patch.object(installer, 'os', SimpleNamespace(name='nt')), patch.object(installer, 'writable_directory'), patch.object(installer, 'discover_native', return_value={}), patch.object(installer, 'discover_identity', side_effect=ValueError('Local identity rejected')), patch.object(installer, 'check_native_health') as health, patch.object(installer, 'check_native_capabilities') as capabilities, contextlib.redirect_stdout(output):
            blockers = installer.preflight(installer.Installation('two-machine', 'native'), executable, executable)
        health.assert_not_called()
        capabilities.assert_not_called()
        self.assertIn('Local identity rejected', blockers)
        self.assertIn('4. BLOCKED: Local identity rejected', output.getvalue())

    def test_native_health_requires_healthy_response(self):
        """
        GIVEN the installer fixtures used by this case.
        WHEN installer.check_native_health() runs.
        THEN native health requires healthy response.
        """
        with patch.object(installer,'build_opener') as factory:
            response=factory.return_value.open.return_value.__enter__.return_value
            response.status=200
            response.read.return_value=b'Healthy'
            installer.check_native_health('https://localhost:7443', self.identity)
            args,kwargs=factory.return_value.open.call_args
            self.assertEqual(args[0].full_url,'https://localhost:7443/management/health/ready')
            self.assertEqual(kwargs['timeout'],5)
            response.read.return_value=b'live'
            with self.assertRaisesRegex(ValueError,'unexpected readiness'):
                installer.check_native_health('https://localhost:7443', self.identity)

    def test_native_health_explains_failures(self):
        """
        GIVEN the installer case configured with cases.
        WHEN installer.check_native_health() runs.
        THEN the assertions verify native health explains failures.
        """
        cases=[
            (installer.HTTPError('https://localhost',503,'unhealthy',{},None),'available but unhealthy'),
            (installer.HTTPError('https://localhost',404,'missing',{},None),'does not expose'),
            (installer.URLError(ConnectionRefusedError()),'Start the service'),
            (installer.URLError(TimeoutError()),'timed out'),
            (installer.URLError(installer.ssl.SSLCertVerificationError()),'certificate is not trusted'),
        ]
        for error,message in cases:
            with self.subTest(message=message), patch.object(installer,'build_opener') as factory:
                factory.return_value.open.side_effect=error
                with self.assertRaisesRegex(ValueError,message):
                    installer.check_native_health('https://localhost:7443', self.identity)

    def test_native_health_rejects_remote_or_insecure_endpoints(self):
        """
        GIVEN the installer fixtures used by this case.
        WHEN installer.check_native_health() runs.
        THEN native health rejects remote or insecure endpoints.
        """
        for endpoint in ['http://localhost:7443','https://remote.example:7443','https://user:pass@localhost:7443']:
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError,'local HTTPS'):
                installer.check_native_health(endpoint)


    def test_prerequisite_results_are_numbered_and_failures_reported_once(self):
        """
        GIVEN the installer fixtures used by this case.
        WHEN output.getvalue().splitlines() runs.
        THEN prerequisite results are numbered and failures reported once.
        """
        output=io.StringIO()
        with patch.object(installer,'writable_directory',side_effect=PermissionError), patch.object(installer.getpass,'getuser',return_value='test-admin'), patch.object(installer.swarm,'read_settings',return_value={'docker_context':'test'}), patch.object(installer.swarm,'Docker') as docker, contextlib.redirect_stdout(output):
            docker.return_value.run.return_value=json.dumps({'Swarm':{'ControlAvailable':True},'OSType':'linux'})
            blockers=installer.preflight(installer.Installation('two-machine','docker'),Path('settings/development.json'),None)
        lines=output.getvalue().splitlines()
        self.assertEqual(lines[0],'Checking prerequisites')
        numbered=[line for line in lines if line and line[0].isdigit()]
        self.assertEqual(numbered[0],'1. Local installation account: test-admin')
        self.assertEqual([int(line.split('.')[0]) for line in numbered],list(range(1,7)))
        self.assertEqual(len(blockers),1)
        self.assertIn('Docker engine: current account has access via context test.', output.getvalue())
        self.assertNotIn('elevated', output.getvalue().lower())
        for blocker in blockers:
            self.assertEqual(output.getvalue().count(blocker),1)






    def test_stopped_service_is_detected_from_its_executable(self):
        """
        GIVEN the installer fixtures used by this case.
        WHEN installer.find_native_app() runs.
        THEN stopped service is detected from its executable.
        """
        with tempfile.TemporaryDirectory() as directory:
            executable=Path(directory)/'RokoRAG.Agent.Host.exe'
            executable.touch()
            with patch.object(installer,'discover_native',return_value={'service_executable':str(executable),'executable':None}):
                self.assertEqual(installer.find_native_app(),executable.resolve())

    def test_bare_deploy_starts_step_selection_even_with_an_existing_stack(self):
        """
        GIVEN installer with an existing stack.
        WHEN deploy.main() runs.
        THEN bare deploy starts step selection even with an existing stack.
        """
        from scripts import deploy
        with patch.object(deploy.sys,'argv',['deploy.py']), patch.object(deploy,'install_command',return_value=0) as install:
            self.assertEqual(deploy.main(),0)
        install.assert_called_once_with([])



    def test_invalid_layout_role_pairs_are_rejected(self):
        """
        GIVEN the installer fixtures used by this case.
        WHEN installer.Installation() runs.
        THEN invalid layout role pairs are rejected.
        """
        for layout,role in [('one-machine','native'),('two-machine','both'),('two-machine',None)]:
            with self.subTest(layout=layout,role=role), self.assertRaises(ValueError):
                installer.Installation(layout,role)
