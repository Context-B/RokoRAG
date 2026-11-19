import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import mcp_package as package


class PackagingTests(unittest.TestCase):
    def test_mcp_authentication_needs_only_resource_url(self):
        """
        GIVEN the MCP package fixtures used by this case.
        WHEN package.main() runs.
        THEN args equals the expected value and SystemExit is raised.
        """
        args = package.manifest('https://host/mcp', '0.3.0', 'windows', False)['server']['mcp_config']['args']
        self.assertEqual(args, ['--url', 'https://host/mcp', '--capture', 'off', '--oauth', '--client', 'claude'])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            package.main(['--url', 'https://host/mcp', '--auth-spn', 'HTTP/native'])

    def test_windows_auth_arguments_and_targets(self):
        """
        GIVEN the MCP package case configured with auth.
        WHEN package.manifest() runs.
        THEN Windows auth arguments and targets.
        """
        auth = 'https://native.example:7451/auth/windows/token'
        args = package.manifest('https://host/mcp', '0.2.0', 'windows', False,
                                auth)['server']['mcp_config']['args']
        self.assertEqual(args[-2:], ['--auth-url', auth])
        self.assertNotIn('--oauth', args)
        with self.assertRaises(ValueError):
            package.manifest('https://host/mcp', '0.2.0', 'darwin', False, auth)
        calls = []
        def build(command, *, cwd, env, check):
            calls.append((env['GOOS'], env['GOARCH']))
            Path(command[command.index('-o') + 1]).write_bytes(b'binary')
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(package.shutil, 'which', return_value='go'), \
                patch.object(package.subprocess, 'run', side_effect=build), \
                contextlib.redirect_stdout(io.StringIO()):
            package.build_bundles('https://host/mcp', '0.2.0', directory, auth)
            self.assertEqual(calls, [('windows', 'amd64'), ('windows', 'arm64')])
            self.assertEqual(len(list(Path(directory).glob('*.mcpb'))), 4)

    def test_validation(self):
        """
        GIVEN the MCP package fixtures used by this case.
        WHEN package.https_url() runs.
        THEN package.https_url() equals 'https://example.test:8443/mcp' and
          argparse.ArgumentTypeError is raised.
        """
        self.assertEqual(package.https_url('https://example.test:8443/mcp'),
                         'https://example.test:8443/mcp')
        for value in ('http://example.test/mcp', 'https://user:pass@host/mcp',
                      'https://host/mcp?token=x', 'https://host/mcp#x',
                      'https://host:wrong/mcp', 'https:///mcp', 'https://host/ bad'):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                package.https_url(value)
        for value in ('1.2', '../1.2.3', 'v1.2.3'):
            with self.assertRaises(argparse.ArgumentTypeError):
                package.version_number(value)

    def test_missing_go_and_build_failure(self):
        """
        GIVEN the MCP package fixtures used by this case.
        WHEN package.build_bundles() runs.
        THEN output.exists() is false and list() equals [].
        """
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'out'
            with patch.object(package.shutil, 'which', return_value=None):
                with self.assertRaisesRegex(RuntimeError, 'Install Go'):
                    package.build_bundles('https://host/mcp', '0.1.0', output)
                self.assertFalse(output.exists())
            with patch.object(package.shutil, 'which', return_value='go'), \
                    patch.object(package.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'go')):
                with self.assertRaisesRegex(RuntimeError, 'windows/amd64'):
                    package.build_bundles('https://host/mcp', '0.1.0', output)
                self.assertEqual(list(output.iterdir()), [])

    def test_all_archives_from_other_directory(self):
        """
        GIVEN the MCP package case configured with calls and original.
        WHEN package.main() runs.
        THEN cwd equals package.MODULE_DIR and check is true.
        """
        calls = []

        def build(command, *, cwd, env, check):
            self.assertEqual(cwd, package.MODULE_DIR)
            self.assertTrue(check)
            self.assertEqual(env['CGO_ENABLED'], '0')
            calls.append((env['GOOS'], env['GOARCH']))
            Path(command[command.index('-o') + 1]).write_bytes(b'binary bytes')

        original = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                with patch.object(package.shutil, 'which', return_value='go'), \
                        patch.object(package.subprocess, 'run', side_effect=build), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(package.main(['--url', 'https://host/mcp', '--out', 'bundles']), 0)
                archives = list(Path('bundles').glob('*.mcpb'))
                self.assertEqual(len(archives), 8)
                self.assertEqual(calls, list(package.TARGETS))
                for path in archives:
                    with zipfile.ZipFile(path) as archive:
                        metadata = json.loads(archive.read('manifest.json'))
                        executable = metadata['server']['entry_point']
                        self.assertEqual(set(archive.namelist()), {'manifest.json', executable})
                        self.assertEqual(archive.read(executable), b'binary bytes')
                        self.assertEqual((archive.getinfo(executable).external_attr >> 16) & 0o777, 0o755)
                        self.assertEqual((archive.getinfo('manifest.json').external_attr >> 16) & 0o777, 0o644)
                        mode = 'raw' if '-diagnostic' in path.name else 'off'
                        self.assertEqual(metadata['server']['mcp_config']['args'],
                                         ['--url', 'https://host/mcp', '--capture', mode, '--oauth', '--client', 'claude'])
                        self.assertEqual(executable.endswith('.exe'), 'windows' in path.name)
                        self.assertEqual(metadata['compatibility']['platforms'],
                                         ['win32' if 'windows' in path.name else 'darwin'])
                with patch.object(package, 'build_bundles') as mocked:
                    package.main(['--url', 'https://host/mcp'])
                    self.assertEqual(mocked.call_args.args[2], package.MODULE_DIR / 'dist')
            finally:
                os.chdir(original)


if __name__ == '__main__':
    unittest.main()
