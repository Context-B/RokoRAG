import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from console.services import ingress_identity
from scripts.deployment.ingress_manager import Manager
from scripts.deployment.deploy_workflow import DeploymentWorkflow
from scripts.deployment.requests import DeploymentRequest


class IngressIdentityTests(unittest.TestCase):
    @patch('scripts.deployment.identity_maintenance.call')
    def test_exec_loads_secrets_and_reports_only_safe_diagnostics(self, maintenance):
        """
        GIVEN the ingress identity case configured with manager and docker.
        WHEN output.startswith() runs.
        THEN exec loads secrets and reports only safe diagnostics.
        """
        manager = object.__new__(Manager)
        manager.config = {'stack': 'rokorag'}
        docker = Mock()
        for output, message in [
            ('{"status":"error","stage":"identity_state"}', 'database connectivity'),
            ('{"status":"error","stage":"discovery"}', 'CA trust'),
            ('secret-password in traceback', 'did not return a valid result'),
        ]:
            with self.subTest(output=output):
                docker.run.side_effect = ['container-id']
                maintenance.return_value = json.loads(output) if output.startswith('{') else output
                with self.assertRaisesRegex(ValueError, message) as error:
                    manager.reconcile_identity(docker)
                self.assertNotIn('secret-password', str(error.exception))
                maintenance.assert_called_with(docker, manager.config, 'ingress')
        for status in ('ok', 'skipped'):
            docker.run.side_effect = ['container-id']
            maintenance.return_value = {'status': status}
            manager.reconcile_identity(docker)

    def test_child_reports_stage_without_exception_contents(self):
        """
        GIVEN the ingress identity fixtures used by this case.
        WHEN ingress_identity.main() runs.
        THEN child reports stage without exception contents.
        """
        service = Mock()
        service.get_state.return_value.setup_required = False
        service.get_state.return_value.identity_mode = 'local'
        with patch.object(ingress_identity.IdentityBootstrapService, 'from_environment', return_value=service) as factory:
            factory.side_effect = KeyError('secret-password')
            self.assertEqual(ingress_identity.main(), {'status': 'error', 'stage': 'credentials'})
            factory.side_effect = None
            service.get_state.side_effect = RuntimeError('postgresql://secret-password')
            self.assertEqual(ingress_identity.main(), {'status': 'error', 'stage': 'identity_state'})
            service.get_state.side_effect = None
            service.keycloak.provision_base_realm.side_effect = RuntimeError('secret-password')
            self.assertEqual(ingress_identity.main(), {'status': 'error', 'stage': 'client_configuration'})

    def test_discovery_success_failure_and_unconfigured_identity(self):
        """
        GIVEN the ingress identity case configured with issuer.
        WHEN ingress_identity.main() runs.
        THEN ingress_identity.main() equals {'status': 'ok'} and ingress_identity.main()
          equals {'status': 'error', 'stage': 'issuer'}.
        """
        service = Mock()
        service.get_state.return_value.setup_required = False
        service.get_state.return_value.identity_mode = 'local'
        issuer = 'https://server/identity/realms/rokorag'
        with patch.object(ingress_identity.IdentityBootstrapService, 'from_environment', return_value=service), \
             patch.dict('os.environ', {'KEYCLOAK_PUBLIC_URL': 'https://server/identity'}), \
             patch.object(ingress_identity, 'urlopen') as fetch:
            fetch.return_value.__enter__.return_value = io.StringIO(json.dumps({'issuer': issuer}))
            self.assertEqual(ingress_identity.main(), {'status': 'ok'})
            fetch.return_value.__enter__.return_value = io.StringIO('{"issuer":"wrong"}')
            self.assertEqual(ingress_identity.main(), {'status': 'error', 'stage': 'issuer'})
            fetch.side_effect = OSError('secret-password')
            self.assertEqual(ingress_identity.main(), {'status': 'error', 'stage': 'discovery'})
            service.get_state.return_value.setup_required = True
            fetch.reset_mock()
            self.assertEqual(ingress_identity.main(), {'status': 'skipped'})
            fetch.assert_not_called()

    def test_failed_verification_keeps_pending_marker_for_retry(self):
        """
        GIVEN the ingress identity fixtures used by this case.
        WHEN flow.verification() runs.
        THEN failed verification keeps pending marker for retry.
        """
        with tempfile.TemporaryDirectory() as directory:
            manager = object.__new__(Manager)
            manager.root = Path(directory)
            manager.save('setup-identity', {'pending': True})
            manager.reconcile_identity = Mock(side_effect=[ValueError('verification failed'), None])
            manager.verify = Mock()
            flow = DeploymentWorkflow(DeploymentRequest('setup', Path(directory) / 'settings.json'), Mock())
            flow.choices.config = {'stack': 'rokorag', 'native_agent': False, 'ingress': {'revision': 'abc'}}
            flow.stack = {'services': {}}
            flow.docker = Mock()
            flow.facts.changes_required = True
            with patch('scripts.deployment.ingress_manager.Manager', return_value=manager), \
                    patch('scripts.deployment.tde.verify_database'):
                with self.assertRaisesRegex(ValueError, 'verification failed'):
                    flow.verification()
                self.assertEqual(manager.document('setup-identity'), {'pending': True})
                manager.verify.assert_not_called()
                flow.verification()
            self.assertEqual(manager.document('setup-identity'), {'pending': False})
            self.assertEqual(manager.reconcile_identity.call_count, 2)
            manager.verify.assert_called_once()
