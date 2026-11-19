import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.deployment import installation_paths as paths, docker_operations as ops
from scripts.setup import install_state


class InstallationStateTests(unittest.TestCase):
    def test_runtime_routing_preserves_imported_settings_before_engine_access(self):
        """
        GIVEN the installation state fixtures used by this case.
        WHEN install_state.migrate() runs.
        THEN runtime routing preserves imported settings before engine access.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'extracted'
            old = source / '.local/setup/windows.json'
            old.parent.mkdir(parents=True)
            original = {'stack': 'rokorag', 'docker_context': 'default',
                        'wsl_distribution': 'Ubuntu', 'settings': {'retained': 'value'}}
            old.write_text(json.dumps(original))
            target = root / 'installed/settings.json'
            sid = 'S-1-5-21-111-222-333-1001'
            with patch.object(ops, 'read_settings', side_effect=lambda p: json.loads(p.read_text())), \
                 patch.object(ops, 'Docker') as docker:
                install_state.migrate(target, 'default', 'Ubuntu', source, runtime_sid=sid)
            saved = json.loads(target.read_text())
            self.assertEqual(saved['settings'], original['settings'])
            self.assertEqual(saved['wsl_runtime_sid'], sid)
            self.assertEqual(docker.call_args.args[0], saved)

    def test_platform_state_locations(self):
        """
        GIVEN the installation state fixtures used by this case.
        WHEN paths.installation_directory() runs.
        THEN paths.installation_directory() equals Path() and paths.settings_path()
          equals Path(expected) / 'settings.json'.
        """
        for platform, expected in (
            ('win32', 'system-data/RokoRAG/installations/rokorag'),
            ('linux', '/var/lib/rokorag/installations/rokorag'),
            ('darwin', '/Library/Application Support/RokoRAG/installations/rokorag'),
        ):
            with self.subTest(platform=platform), patch.object(paths.sys, 'platform', platform), patch.dict(paths.os.environ, {'ProgramData': 'system-data'}):
                self.assertEqual(paths.installation_directory(), Path(expected))
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    (root / '.release-bundle').touch()
                    self.assertEqual(paths.settings_path(root), Path(expected) / 'settings.json')
                    self.assertEqual(paths.runtime_directory(root), Path(expected))
                    (root / '.release-bundle').unlink()
                    self.assertEqual(paths.runtime_directory(root), root / '.local')

    def test_release_state_is_independent_of_extraction_and_config_path(self):
        """
        GIVEN the installation state fixtures used by this case.
        WHEN ops.state_path() runs.
        THEN release state is independent of extraction and config path.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            configs = [root / 'first.json', root / 'other.json']
            for config in configs:
                config.write_text('{"stack":"rokorag"}')
            with patch.object(ops, 'installed_release', return_value=True), patch.object(paths.sys, 'platform', 'win32'), patch.dict(paths.os.environ, {'ProgramData': str(root / 'data')}):
                self.assertEqual(ops.state_path(configs[0]), ops.state_path(configs[1]))
                self.assertEqual(ops.state_path(configs[0]), root / 'data/RokoRAG/installations/rokorag/state.json')

    def state(self):
        return {'state_version': 1, 'installation': {'stack': 'rokorag', 'docker_context': 'old'},
                'secrets': {'POSTGRES_PASSWORD': {'name': 'password', 'fingerprint': 'hash'}},
                'volumes': {'database': 'creation-time'}}

    def engine(self):
        docker = Mock()
        docker.run.return_value = '{"ID":"engine-1"}'
        docker.inspect.side_effect = lambda kind, name: ({'Spec': {'Labels': {'rokorag.fingerprint': 'hash'}}}
                                                        if kind == 'secret' else {'CreatedAt': 'creation-time'})
        return docker

    def test_migration_checks_secret_volume_and_engine_identity(self):
        """
        GIVEN the installation state case configured with docker and state.
        WHEN install_state.verify_state() runs.
        THEN install_state.verify_state() equals 'engine-1'.
        """
        docker = self.engine()
        state = self.state()
        self.assertEqual(install_state.verify_state(docker, state, 'rokorag'), 'engine-1')
        state['engine_id'] = 'other'
        with self.assertRaisesRegex(ValueError, 'another Docker engine'):
            install_state.verify_state(docker, state, 'rokorag')
        state.pop('engine_id')
        state['secrets']['POSTGRES_PASSWORD']['fingerprint'] = 'changed'
        with self.assertRaisesRegex(ValueError, 'secret reference'):
            install_state.verify_state(docker, state, 'rokorag')
        state = self.state()
        state['volumes']['database'] = 'replacement'
        with self.assertRaisesRegex(ValueError, 'data volume'):
            install_state.verify_state(docker, state, 'rokorag')

    def test_migration_preserves_original_and_journals(self):
        """
        GIVEN the installation state fixtures used by this case.
        WHEN install_state.migrate() runs.
        THEN migration preserves original and journals.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'extracted'
            old = source / '.local/swarm/original.state.json'
            old.parent.mkdir(parents=True)
            old.write_text(json.dumps(self.state()))
            journal = old.with_suffix('.factory-reset.json')
            journal.write_text('{"checkpoint":"preserved"}')
            target = root / 'programdata/settings.json'
            target.parent.mkdir()
            target.write_text('{}')
            settings = {'stack': 'rokorag', 'docker_context': 'default', 'wsl_distribution': 'Ubuntu-24.04'}
            with patch.object(install_state, 'configure'), patch.object(ops, 'read_settings', return_value=settings), patch.object(ops, 'Docker', return_value=self.engine()):
                install_state.migrate(target, 'default', 'Ubuntu-24.04', source)
            state = json.loads((target.parent / 'state.json').read_text())
            self.assertEqual(state['engine_id'], 'engine-1')
            self.assertEqual(state['installation'], settings)
            self.assertTrue(old.exists())
            self.assertTrue((target.parent / 'migration-backup/original.state.json').exists())
            self.assertEqual((target.parent / 'state.factory-reset.json').read_text(), journal.read_text())

    def test_management_blocks_wrong_engine(self):
        """
        GIVEN the installation state fixtures used by this case.
        WHEN ops.verify_installation_engine() runs.
        THEN management blocks wrong engine.
        """
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / 'state.json'
            state.write_text('{"engine_id":"different"}')
            with patch.object(ops, 'installed_release', return_value=True), patch.object(ops, 'state_path', return_value=state):
                with self.assertRaisesRegex(ops.DeploymentError, 'engine identity'):
                    ops.verify_installation_engine(self.engine(), {}, Path('settings.json'))


if __name__ == '__main__':
    unittest.main()
