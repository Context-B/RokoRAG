# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Public command routing, with no Docker or Native side effects."""
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import deploy


class DeploymentCommandTests(unittest.TestCase):
    def test_install_entry_points(self):
        """
        GIVEN the deploy fixtures used by this case.
        WHEN deploy.main() runs.
        THEN deploy.main() equals 0 and install receives the expected call.
        """
        for arguments, forwarded in (([], []), (['install', '--yes'], ['--yes']),
                                     (['--layout', 'one-machine'], ['--layout', 'one-machine'])):
            with self.subTest(arguments=arguments), patch.object(deploy, 'install_command', return_value=0) as install:
                self.assertEqual(deploy.main(arguments), 0)
                install.assert_called_once_with(forwarded)

    def test_deployment_commands_and_update_shortcuts(self):
        """
        GIVEN the deploy fixtures used by this case.
        WHEN deploy.main() runs.
        THEN deploy.main() equals 0 and command receives the expected call.
        """
        for operation in ('setup', 'update', 'repair', 'plan', 'status', 'explain', 'gpu', 'engine'):
            with self.subTest(operation=operation), patch.object(deploy, 'deployment_command', return_value=0) as command:
                self.assertEqual(deploy.main([operation]), 0)
                command.assert_called_once_with([operation])
        for option in ('--rebuild', '--verbose'):
            with patch.object(deploy, 'deployment_command', return_value=0) as command:
                self.assertEqual(deploy.main([option]), 0)
                command.assert_called_once_with(['update', option], implicit_update=True)

    def test_removed_compose_flags_never_start_installation(self):
        """
        GIVEN the deploy fixtures used by this case.
        WHEN deploy.main() runs.
        THEN SystemExit is raised and error.exception.code equals 2.
        """
        for flag in ('--mode', '--env-file', '--example-file', '--domain'):
            for arguments in ([flag, 'value'], ['install', flag + '=value']):
                errors = io.StringIO()
                with self.subTest(arguments=arguments), patch.object(deploy.installer, 'execute') as install, \
                     patch.object(deploy.operations, 'execute') as execute, contextlib.redirect_stderr(errors):
                    with self.assertRaises(SystemExit) as error:
                        deploy.main(arguments)
                    self.assertEqual(error.exception.code, 2)
                    install.assert_not_called()
                    execute.assert_not_called()
                    self.assertIn('Use deploy.py install', errors.getvalue())

    def test_help_has_current_commands_and_does_not_run_workflows(self):
        """
        GIVEN the deploy fixtures used by this case.
        WHEN deploy.main() runs.
        THEN help has current commands and does not run workflows.
        """
        for args in (['--help'], ['install', '--help'], ['update', '--help']):
            output = io.StringIO()
            with patch.object(deploy.installer, 'execute') as install, \
                 patch.object(deploy.operations, 'execute') as execute, contextlib.redirect_stdout(output):
                try:
                    self.assertEqual(deploy.main(args), 0)
                except SystemExit as error:
                    self.assertEqual(error.code, 0)
                install.assert_not_called()
                execute.assert_not_called()
            self.assertIn('update', output.getvalue())
            self.assertNotIn('--example-file', output.getvalue())

    def test_install_and_update_pass_typed_requests(self):
        """
        GIVEN the deploy fixtures used by this case.
        WHEN deploy.main() runs.
        THEN deploy.main() equals 0 and request.config equals Path().
        """
        with patch.object(deploy.installer, 'execute', return_value=0) as install:
            self.assertEqual(deploy.main(['install', '--config', 'saved.json', '--yes']), 0)
        request = install.call_args.args[0]
        self.assertEqual(request.config, Path('saved.json'))
        self.assertTrue(request.yes)
        with patch.object(deploy.operations, 'execute', return_value=0) as update, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(deploy.main(['update', '--config', 'saved.json', '--rebuild']), 0)
        self.assertEqual(update.call_args.args[0].operation, 'update')
        self.assertTrue(update.call_args.args[0].rebuild)

    def test_unknown_command_is_an_error(self):
        """
        GIVEN the deploy fixtures used by this case.
        WHEN contextlib.redirect_stderr() runs.
        THEN unknown command is an error.
        """
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            deploy.main(['compose'])
        self.assertEqual(error.exception.code, 2)

    def test_direct_script_invocation_from_another_directory(self):
        """
        GIVEN the deploy case configured with root and cases.
        WHEN subprocess.run() runs.
        THEN result.returncode equals 0 and 'usage:' appears in result.stdout.lower().
        """
        root = Path(__file__).resolve().parents[1]
        cases = [('deploy.py', ['--help']), ('deploy.py', ['install', '--help']),
                 ('deploy.py', ['update', '--help']), ('start.py', ['--help']),
                 ('stop.py', ['--help']), ('restart.py', ['--help'])]
        with tempfile.TemporaryDirectory() as directory:
            for script, args in cases:
                with self.subTest(script=script, args=args):
                    result = subprocess.run([sys.executable, str(root / 'scripts' / script), *args],
                                            cwd=directory, capture_output=True, text=True, timeout=20)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('usage:', result.stdout.lower())


if __name__ == '__main__':
    unittest.main()
