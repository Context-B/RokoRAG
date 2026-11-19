import base64
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.setup import runtime_wsl
from scripts.deployment.docker_operations import Docker, DeploymentError, linux_bind
from deployment.swarm.docker_target import ensure_connection

SID = 'S-1-5-21-111-222-333-1001'


class RuntimeWslTests(unittest.TestCase):
    def test_bridge_launcher_does_not_depend_on_working_directory(self):
        """
        GIVEN the runtime WSL fixtures used by this case.
        WHEN runtime_wsl.prefix() runs.
        THEN bridge launcher does not depend on working directory.
        """
        command = runtime_wsl.prefix(SID)
        self.assertTrue(Path(command[1]).is_absolute())
        self.assertEqual(Path(command[1]).name, 'runtime_wsl.py')

    def test_account_routing_and_windows_path_translation(self):
        """
        GIVEN the runtime WSL fixtures used by this case.
        WHEN runtime_wsl.prefix() runs.
        THEN command[:len(runtime_wsl.prefix(SID))] equals runtime_wsl.prefix() and
          '/mnt/c/input' appears in command.
        """
        with patch('sys.platform', 'win32'), patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, '/mnt/c/input', '')) as run:
            docker = Docker({'wsl_distribution': 'Ubuntu', 'wsl_runtime_sid': SID})
            command = docker.command(['cp', r'C:\input', 'container:/input'])
            self.assertEqual(command[:len(runtime_wsl.prefix(SID))], runtime_wsl.prefix(SID))
            self.assertIn('/mnt/c/input', command)
            self.assertEqual(run.call_args.args[0][:len(runtime_wsl.prefix(SID))], runtime_wsl.prefix(SID))
            self.assertEqual(linux_bind(r'C:\input', 'Ubuntu', SID), '/mnt/c/input')

    def test_binary_input_output_and_no_credential_arguments(self):
        """
        GIVEN the runtime WSL fixtures used by this case.
        WHEN runtime_wsl.invoke() runs.
        THEN result equals (0, b'/x00/xff', b'') and 'secret-value' is absent from
          str().
        """
        response = {'code': 0, 'stdout': base64.b64encode(b'\x00\xff').decode(), 'stderr': ''}
        with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(response), '')) as run:
            result = runtime_wsl.invoke(SID, ['-d', 'Ubuntu', '--exec', 'docker', 'secret', 'create', 'test', '-'], b'secret-value')
        self.assertEqual(result, (0, b'\x00\xff', b''))
        self.assertNotIn('secret-value', str(run.call_args.args[0]))
        self.assertEqual(base64.b64decode(json.loads(run.call_args.kwargs['input'])['input']), b'secret-value')

    def test_invalid_account_never_launches_command(self):
        """
        GIVEN the runtime WSL fixtures used by this case.
        WHEN runtime_wsl.invoke() runs.
        THEN ValueError is raised and run receives no calls.
        """
        with patch('subprocess.run') as run:
            for invalid in ('', 'S-1-5-18', SID + '; command', None):
                with self.assertRaises(ValueError):
                    runtime_wsl.invoke(invalid, [])
            run.assert_not_called()

    def test_failed_bridge_never_falls_back_to_admin_wsl(self):
        """
        GIVEN the runtime WSL fixtures used by this case.
        WHEN subprocess.CompletedProcess() runs.
        THEN run.call_count equals 1.
        """
        with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 1, '', 'private detail')) as run:
            with self.assertRaisesRegex(ValueError, 'task unavailable'):
                runtime_wsl.invoke(SID, ['--list'])
            self.assertEqual(run.call_count, 1)

    def test_saved_account_cannot_change_silently(self):
        """
        GIVEN the runtime WSL fixtures used by this case.
        WHEN path.read_text() runs.
        THEN saved account cannot change silently.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            path.write_text(json.dumps({'wsl_distribution': 'Ubuntu'}))
            runtime_wsl.configure(path, SID)
            self.assertEqual(json.loads(path.read_text())['wsl_runtime_sid'], SID)
            with self.assertRaisesRegex(ValueError, 'migration'):
                runtime_wsl.configure(path, SID[:-1] + '2')

    def test_unavailable_runtime_does_not_offer_admin_target(self):
        """
        GIVEN the runtime WSL fixtures used by this case.
        WHEN ensure_connection() runs.
        THEN unavailable runtime does not offer admin target.
        """
        with patch('sys.platform', 'win32'), patch('sys.stdin.isatty', return_value=True), \
             patch.object(Docker, 'run', side_effect=DeploymentError('offline')), \
             patch('deployment.swarm.docker_target.configure') as configure:
            with self.assertRaisesRegex(DeploymentError, 'will not fall back'):
                ensure_connection(Path('settings.json'), {'wsl_distribution': 'Ubuntu', 'wsl_runtime_sid': SID})
            configure.assert_not_called()
