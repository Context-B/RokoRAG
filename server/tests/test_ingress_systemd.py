"""Regression checks for host-service unit generation and installation."""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from scripts.deployment import ingress_service as service


class SystemdUnitTests(unittest.TestCase):
    def test_paths_with_and_without_spaces(self):
        """
        GIVEN ingress systemd with and without spaces.
        WHEN service.unit_text() runs.
        THEN '/nWorkingDirectory=' + root + '/n' appears in unit and
          f'ExecStart="{root}/.venv/bin/python"' appears in unit.
        """
        for root in ('/opt/rokorag', '/opt/RokoRAG release'):
            with self.subTest(root=root):
                unit = service.unit_text(root + '/.venv/bin/python', root, root + '/settings.json')
                self.assertIn('\nWorkingDirectory=' + root + '\n', unit)
                self.assertIn(f'ExecStart="{root}/.venv/bin/python"', unit)
                self.assertIn(f'--config "{root}/settings.json"', unit)

    def test_invalid_path_characters_are_rejected(self):
        """
        GIVEN the ingress systemd fixtures used by this case.
        WHEN service.unit_text() runs.
        THEN invalid path characters are rejected.
        """
        for suffix in ('\nInjected=true', '\r', '\t', '"', '%n', '$HOME', '\\'):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                service.unit_text('/bin/python', '/opt/app' + suffix, '/opt/settings.json')

    def test_failed_validation_preserves_installed_unit_and_reports_reason(self):
        """
        GIVEN the ingress systemd fixtures used by this case.
        WHEN service.install_unit() runs.
        THEN failed validation preserves installed unit and reports reason.
        """
        with patch.object(service, 'write') as write, patch.object(service.subprocess, 'run',
                return_value=Mock(returncode=1, stderr='WorkingDirectory: path is not absolute', stdout='')) as run:
            with self.assertRaisesRegex(ValueError, 'path is not absolute'):
                service.install_unit('rokorag-ingress-test.service', 'invalid')
            self.assertEqual(write.call_count, 1)
            self.assertNotEqual(write.call_args.args[0].parent, Path('/etc/systemd/system'))
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][:2], ['systemd-analyze', 'verify'])

    def test_successful_validation_precedes_install_and_start(self):
        """
        GIVEN the ingress systemd case configured with events.
        WHEN service.install_unit() runs.
        THEN events[1] equals ('run', ['systemd-analyze', 'verify']) and events[2]
          equals the expected value.
        """
        events = []
        def write(path, *args):
            events.append(('write', str(path)))
        def run(command, **kwargs):
            events.append(('run', command[:2]))
            return Mock(returncode=0)
        with patch.object(service, 'write', side_effect=write), patch.object(service.subprocess, 'run', side_effect=run):
            service.install_unit('rokorag-ingress-test.service', 'valid')
        self.assertEqual(events[1], ('run', ['systemd-analyze', 'verify']))
        self.assertEqual(events[2], ('write', str(Path('/etc/systemd/system/rokorag-ingress-test.service'))))
        self.assertEqual(events[3:], [('run', ['systemctl', 'daemon-reload']),
                                    ('run', ['systemctl', 'enable']), ('run', ['systemctl', 'restart'])])
