import base64
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from scripts import deploy
from scripts.deployment import swarm_credentials as credentials
from scripts.deployment.docker_operations import SECRET_KEYS, DeploymentError


class SwarmCredentialTests(unittest.TestCase):
    def test_fresh_secrets_go_to_stdin_and_state_has_only_references(self):
        """
        GIVEN the swarm credentials case configured with docker.
        WHEN credentials.initialize() runs.
        THEN fresh secrets go to stdin and state has only references.
        """
        docker = Mock()
        docker.inspect.return_value = None
        config = {'stack': 'rokorag', 'docker_context': 'test', 'secrets': {}}
        with tempfile.TemporaryDirectory() as directory:
            saved = Path(directory) / 'state.json'
            credentials.initialize(docker, config, {'volumes': {}}, saved)
            state = saved.read_text()
            values = [call.kwargs['input'] for call in docker.run.call_args_list]
            self.assertEqual(len(values), len(SECRET_KEYS))
            self.assertTrue(all(value not in state for value in values))
            self.assertEqual(set(json.loads(state)['secrets']), SECRET_KEYS)
            docker.reset_mock()
            credentials.initialize(docker, config, {'volumes': {}}, saved)
            docker.run.assert_not_called()

    def test_existing_secrets_or_data_block_new_passwords(self):
        """
        GIVEN the swarm credentials fixtures used by this case.
        WHEN credentials.initialize() runs.
        THEN DeploymentError is raised and docker.run receives no calls.
        """
        for kind in ('secret', 'volume'):
            docker = Mock()
            docker.inspect.side_effect = lambda actual, name: {'Name': name} if actual == kind else None
            with self.assertRaises(DeploymentError):
                credentials.initialize(docker, {'stack': 'rokorag', 'secrets': {}},
                                       {'volumes': {'db': {'name': 'rokorag_postgres'}}}, Path('unused'))
            docker.run.assert_not_called()

    def test_cookie_key_is_32_bytes(self):
        """
        GIVEN the swarm credentials fixtures used by this case.
        WHEN base64.urlsafe_b64decode() runs.
        THEN cookie key is 32 bytes.
        """
        self.assertEqual(len(base64.urlsafe_b64decode(credentials.generated_secret('OAUTH2_PROXY_COOKIE_SECRET'))), 32)

    def test_removed_migration_flags_are_rejected(self):
        """
        GIVEN the swarm credentials fixtures used by this case.
        WHEN contextlib.redirect_stderr() runs.
        THEN removed migration flags are rejected.
        """
        for args in (['install', '--import-env', 'old.env'], ['setup', '--take-over-compose']):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                deploy.main(args)
            self.assertEqual(error.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
