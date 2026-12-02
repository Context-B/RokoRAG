"""Exercise confirmed installation resets through FactoryResetTests using temporary
host state and simulated Docker resources. No deployed stack is required.
"""
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.deployment import factory_reset as reset, docker_operations as ops
from scripts.deployment.requests import InstallRequest, DeploymentRequest


class FactoryResetTests(unittest.TestCase):
    def setUp(self):
        interactive = patch.object(reset.sys.stdin, 'isatty', return_value=True)
        interactive.start()
        self.addCleanup(interactive.stop)

    def fixture(self, root):
        """Create isolated host directories and a Docker inventory for one test stack."""
        maintenance = root / 'identity-maintenance'
        maintenance.mkdir()
        (maintenance / 'state.json').write_text(json.dumps({
            'active': {'client_id': 'old'}, 'retired': True, 'account_deleted': True,
        }))
        for name, replacement in (
            ('directory', lambda config: maintenance),
            ('locked', lambda config: nullcontext(maintenance)),
            ('UNIT_DIRECTORY', root),
        ):
            override = patch('scripts.deployment.identity_maintenance.' + name, replacement)
            override.start()
            self.addCleanup(override.stop)
        identity = root / 'identity'
        identity.mkdir()
        (identity / 'replacement').mkdir()
        for folder in (identity, identity / 'replacement'):
            for name in ('identity.json', 'key.pem', 'client.pem', 'replacement-ready'):
                (folder / name).write_text('test identity')
        (identity / '.lock').write_text('lock')
        identity_patch = patch('deployment.swarm.native_credentials.identity_directory', return_value=identity)
        identity_patch.start()
        self.addCleanup(identity_patch.stop)
        saved = root / 'state.json'
        saved.write_text('{}')
        config = {'stack': 'rokorag', 'docker_context': 'default', '_engine_id': 'engine',
                  'volumes': {'rokorag_postgres': 'created'},
                  'secrets': {'PASSWORD': {'name': 'rokorag_password', 'fingerprint': 'hash'}}}
        objects = {('volume', 'rokorag_postgres'): {'CreatedAt': 'created'},
                   ('secret', 'rokorag_password'): {'ID': 'secret-id', 'Spec': {'Labels': {'rokorag.fingerprint': 'hash'}}}}
        docker = Mock()
        docker.inspect.side_effect = lambda kind, name: objects.get((kind, name))
        docker.run.side_effect = lambda *args, **kwargs: '{"ID":"engine"}' if args[0] == 'info' else ''
        return saved, config, docker, objects

    def test_cancel_does_not_stop_or_delete_anything(self):
        """
        GIVEN the factory reset fixtures used by this case.
        WHEN reset.reset() runs.
        THEN cancel does not stop or delete anything.
        """
        with tempfile.TemporaryDirectory() as directory:
            saved, config, docker, _ = self.fixture(Path(directory))
            with patch.object(ops, 'state_path', return_value=saved), patch('builtins.input', return_value='yes'), patch.object(reset, 'remove_stack') as stop:
                reset.reset(docker, config, saved, 600)
            stop.assert_not_called()
            self.assertFalse(any('rm' in c.args for c in docker.run.call_args_list))
            self.assertEqual(saved.read_text(), '{}')
            self.assertTrue((saved.parent / 'identity/key.pem').exists())
            self.assertTrue((saved.parent / 'identity-maintenance/state.json').is_file())

    def test_reset_retains_key_reference_without_contacting_native(self):
        """
        GIVEN the factory reset fixtures used by this case.
        WHEN reset.reset() runs.
        THEN reset retains key reference without contacting native.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            saved, config, docker, objects = self.fixture(root)
            config['tde'] = {'installation_id': '05231597-cd81-4aae-b0cb-97e19fe7207b'}
            config['native_pairing'] = {'identity': {'endpoint': 'https://native', 'secret': 'do-not-retain'}}
            with patch.object(ops, 'state_path', return_value=saved), patch('builtins.input', return_value='reset rokorag'), \
                 patch.object(reset, 'remove_stack'), patch('scripts.deployment.tde.stop_loader'), \
                 patch('scripts.deployment.tde.clear_runtime_key'), \
                 patch('scripts.deployment.encryption_keys.EncryptionKeys') as keys:
                self.assertTrue(reset.reset(docker, config, saved, 30))
            keys.assert_not_called()
            retained = json.loads((root / 'retained-keys' / (config['tde']['installation_id'] + '.json')).read_text())
            self.assertEqual(retained['installation_id'], config['tde']['installation_id'])
            self.assertEqual(retained['native_identity'], {'endpoint': 'https://native'})
            self.assertEqual(retained['purposes'], [1])
            self.assertEqual(json.loads(saved.read_text())['tde'], {})
            self.assertFalse((root / 'identity/key.pem').exists())

    def test_noninteractive_exact_confirmation_never_deletes(self):
        """
        GIVEN the factory reset fixtures used by this case.
        WHEN reset.reset() runs.
        THEN noninteractive exact confirmation never deletes.
        """
        with tempfile.TemporaryDirectory() as directory:
            saved, config, docker, _ = self.fixture(Path(directory))
            with patch.object(ops, 'state_path', return_value=saved), patch('builtins.input', return_value='reset rokorag') as prompt, \
                 patch.object(reset.sys.stdin, 'isatty', return_value=False), patch.object(reset, 'remove_stack') as remove:
                self.assertFalse(reset.reset(docker, config, saved, 30))
                prompt.assert_not_called()
                remove.assert_not_called()

    def test_reset_clears_state_only_after_success_and_keeps_settings(self):
        """
        GIVEN a deployment with an active host credential for its Keycloak database.
        WHEN an administrator confirms factory reset and resource removal succeeds.
        THEN fresh setup can bootstrap a new maintenance identity using retained settings.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            saved, config, docker, objects = self.fixture(root)
            config['volumes']['rokorag-signoz-clickhouse-data'] = 'signoz-created'
            objects['volume', 'rokorag-signoz-clickhouse-data'] = {'CreatedAt': 'signoz-created'}
            settings = root / 'settings.json'
            settings.write_text('{"keep":"settings"}')
            with patch.object(ops, 'state_path', return_value=saved), patch('builtins.input', return_value='reset rokorag'), patch.object(reset, 'remove_stack'):
                reset.reset(docker, config, settings, 600)
            docker.run.assert_any_call('volume', 'rm', 'rokorag_postgres')
            docker.run.assert_any_call('volume', 'rm', 'rokorag-signoz-clickhouse-data')
            docker.run.assert_any_call('secret', 'rm', 'rokorag_password')
            self.assertEqual(json.loads(saved.read_text())['secrets'], {})
            self.assertEqual(json.loads(saved.read_text())['engine_id'], 'engine')
            self.assertEqual(settings.read_text(), '{"keep":"settings"}')
            self.assertFalse((root / 'identity-maintenance/state.json').exists())
            self.assertFalse(saved.with_suffix('.factory-reset.json').exists())
            self.assertTrue((root / 'identity/.lock').exists())
            for folder in (root / 'identity', root / 'identity/replacement'):
                for name in ('identity.json', 'key.pem', 'client.pem', 'replacement-ready'):
                    self.assertFalse((folder / name).exists())

    def test_failure_keeps_journal_and_old_state_and_retry_rejects_replacement(self):
        """
        GIVEN the factory reset fixtures used by this case.
        WHEN ops.DeploymentError() runs.
        THEN failure keeps journal and old state and retry rejects replacement.
        """
        with tempfile.TemporaryDirectory() as directory:
            saved, config, docker, objects = self.fixture(Path(directory))
            with patch.object(ops, 'state_path', return_value=saved), patch('builtins.input', return_value='reset rokorag'), patch.object(reset, 'remove_stack', side_effect=ops.DeploymentError('in use')):
                with self.assertRaisesRegex(ops.DeploymentError, 'in use'):
                    reset.reset(docker, config, saved, 600)
            self.assertTrue(saved.with_suffix('.factory-reset.json').exists())
            self.assertEqual(saved.read_text(), '{}')
            self.assertTrue((saved.parent / 'identity/key.pem').exists())
            self.assertTrue((saved.parent / 'identity-maintenance/state.json').is_file())
            objects[('volume', 'rokorag_postgres')]['CreatedAt'] = 'replacement'
            with patch.object(ops, 'state_path', return_value=saved), patch.object(reset, 'remove_stack') as stop:
                with self.assertRaisesRegex(ops.DeploymentError, 'was replaced'):
                    reset.reset(docker, config, saved, 600)
                stop.assert_not_called()

    def test_setup_after_reset_provisions_keycloak_bootstrap_password(self):
        """GIVEN the old Keycloak bootstrap administrator was retired,
        WHEN reset completes and setup provisions credentials for the empty database,
        THEN the new installation receives a bootstrap password in its Swarm secret inventory.
        """
        from scripts.deployment import swarm_credentials

        with tempfile.TemporaryDirectory() as directory:
            saved, config, docker, objects = self.fixture(Path(directory))
            with patch.object(ops, 'state_path', return_value=saved), patch.object(reset, 'remove_stack'), \
                 patch('builtins.input', return_value='reset rokorag'):
                self.assertTrue(reset.reset(docker, config, saved, 600))
            objects.clear()
            fresh = {**config, 'secrets': {}}
            stack = {'volumes': {'postgres_data': {'name': 'rokorag_postgres'}}}
            swarm_credentials.initialize(docker, fresh, stack, saved)
            self.assertEqual(fresh['secrets']['KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD']['name'],
                             'rokorag_keycloak_bootstrap_admin_password_v1')

    def test_scope_and_fingerprint_mismatches_block_inventory(self):
        """
        GIVEN the factory reset fixtures used by this case.
        WHEN reset.inventory() runs.
        THEN the assertions verify scope and fingerprint mismatches block inventory.
        """
        with tempfile.TemporaryDirectory() as directory:
            _, config, docker, objects = self.fixture(Path(directory))
            config['volumes']['other_database'] = 'created'
            with self.assertRaisesRegex(ops.DeploymentError, 'outside'):
                reset.inventory(docker, config)
            del config['volumes']['other_database']
            objects[('secret', 'rokorag_password')]['Spec']['Labels']['rokorag.fingerprint'] = 'changed'
            with self.assertRaisesRegex(ops.DeploymentError, 'fingerprint'):
                reset.inventory(docker, config)

    def test_hyphenated_volume_identity_mismatch_blocks_reset(self):
        """
        GIVEN the factory reset fixtures used by this case.
        WHEN reset.reset() runs.
        THEN hyphenated volume identity mismatch blocks reset.
        """
        with tempfile.TemporaryDirectory() as directory:
            saved, config, docker, objects = self.fixture(Path(directory))
            config['volumes']['rokorag-signoz-clickhouse-data'] = 'original'
            objects['volume', 'rokorag-signoz-clickhouse-data'] = {'CreatedAt': 'replacement'}
            with patch.object(ops, 'state_path', return_value=saved), patch.object(reset, 'remove_stack') as stop:
                with self.assertRaisesRegex(ops.DeploymentError, 'identity changed'):
                    reset.reset(docker, config, saved, 600)
            stop.assert_not_called()
            self.assertFalse(any('rm' in call.args for call in docker.run.call_args_list))

    def test_other_installation_volume_names_block_inventory(self):
        """
        GIVEN the factory reset fixtures used by this case.
        WHEN reset.inventory() runs.
        THEN the assertions verify other installation volume names block inventory.
        """
        for name in ('other-signoz-clickhouse-data', 'rokorag2-signoz-clickhouse-data'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                _, config, docker, _ = self.fixture(Path(directory))
                config['volumes'][name] = 'created'
                with self.assertRaisesRegex(ops.DeploymentError, 'outside'):
                    reset.inventory(docker, config)

    def test_readiness_defaults_allow_fifteen_minutes(self):
        """
        GIVEN the factory reset fixtures used by this case.
        WHEN the test evaluates the prepared state.
        THEN readiness defaults allow fifteen minutes.
        """
        self.assertEqual(InstallRequest(Path('settings.json')).timeout, 900)
        self.assertEqual(DeploymentRequest('setup', Path('settings.json')).timeout, 900)

    def test_inventory_tolerates_removed_task_but_not_uninspectable_container(self):
        """
        GIVEN the factory reset fixtures used by this case.
        WHEN reset.inventory() runs.
        THEN reset.inventory(docker, config)['container'] equals {}.
        """
        for remaining in ('', 'full-id'):
            with self.subTest(remaining=remaining), tempfile.TemporaryDirectory() as directory:
                _, config, docker, _ = self.fixture(Path(directory))
                docker.run.side_effect = lambda *args, **kw: (
                    remaining if '--no-trunc' in args else 'short-id' if args[0] == 'ps' else '')
                if remaining:
                    with self.assertRaisesRegex(ops.DeploymentError, 'still exists'):
                        reset.inventory(docker, config)
                else:
                    self.assertEqual(reset.inventory(docker, config)['container'], {})

    def test_inventory_checks_container_owner_and_records_full_id(self):
        """
        GIVEN the factory reset fixtures used by this case.
        WHEN reset.inventory() runs.
        THEN inventory checks container owner and records full ID.
        """
        with tempfile.TemporaryDirectory() as directory:
            _, config, docker, objects = self.fixture(Path(directory))
            docker.run.side_effect = lambda *args, **kw: 'short-id' if args[0] == 'ps' else ''
            objects['container', 'short-id'] = {'Id': 'full-id', 'Config': {'Labels': {'com.docker.stack.namespace': 'rokorag'}}}
            self.assertEqual(reset.inventory(docker, config)['container'], {'full-id': 'full-id'})
            objects['container', 'short-id']['Config']['Labels']['com.docker.stack.namespace'] = 'other'
            with self.assertRaisesRegex(ops.DeploymentError, 'ownership mismatch'):
                reset.inventory(docker, config)


if __name__ == '__main__':
    unittest.main()
