import contextlib
import io
import unittest
from unittest.mock import Mock, patch

from scripts.deployment import windows_prerequisites as checks
from scripts.deployment.install_workflow import InstallWorkflow
from scripts.deployment.requests import InstallRequest
from pathlib import Path


class WindowsPrerequisiteTests(unittest.TestCase):
    def diagnose(self, config=None, facts=None, responses=None):
        docker = Mock()
        docker.run.side_effect = RuntimeError('unavailable')
        with patch.object(checks.sys, 'platform', 'win32'), \
             patch.object(checks, 'windows_facts', return_value=facts or {}), \
             patch.object(checks, 'probe', side_effect=responses or [(None, ''), (None, ''), (None, '')]):
            return '\n'.join(checks.diagnose(config or {'docker_context': 'desktop-linux'}, docker))

    def test_missing_dependencies_explain_commands_and_restart(self):
        """
        GIVEN the Windows prerequisites fixtures used by this case.
        WHEN self.diagnose() runs.
        THEN text appears in output and 'Install Docker Desktop' is absent from output.
        """
        output = self.diagnose()
        for text in ('UNKNOWN', 'wsl --install -d Ubuntu-24.04', 'Administrator PowerShell',
                     'Restart', 'Install Docker Engine', 'same deploy.py install command'):
            self.assertIn(text, output)
        self.assertNotIn('Install Docker Desktop', output)

    def test_working_engine_does_not_probe_host(self):
        """
        GIVEN the Windows prerequisites fixtures used by this case.
        WHEN checks.diagnose() runs.
        THEN working engine does not probe host.
        """
        with patch.object(checks.sys, 'platform', 'win32'), patch.object(checks, 'probe') as probe:
            self.assertEqual(checks.diagnose({}, Mock(run=Mock(return_value='{"OSType":"linux"}'))), [])
            probe.assert_not_called()

    def test_remote_context_never_requires_local_wsl(self):
        """
        GIVEN the Windows prerequisites fixtures used by this case.
        WHEN self.diagnose() runs.
        THEN remote context never requires local WSL.
        """
        self.assertEqual(self.diagnose({'docker_context': 'remote'}, responses=[
            (0, '[{"Endpoints":{"docker":{"Host":"ssh://lab"}}}]')]), '')

    def test_unknown_named_context_defers_to_engine_selection(self):
        """
        GIVEN the Windows prerequisites fixtures used by this case.
        WHEN self.diagnose() runs.
        THEN self.diagnose() equals ''.
        """
        self.assertEqual(self.diagnose({'docker_context': 'saved-remote'}, responses=[(1, '')]), '')

    def test_old_wsl_and_nested_virtualization(self):
        """
        GIVEN the Windows prerequisites fixtures used by this case.
        WHEN self.diagnose() runs.
        THEN 'wsl --update' appears in output and 'Hyper-V HOST' appears in output.
        """
        output = self.diagnose(facts={'build': 26100, 'vm': True, 'virtualization': False},
                               responses=[(1, ''), (0, 'WSL version: 1.2.3'), (1, '')])
        self.assertIn('wsl --update', output)
        self.assertIn('Hyper-V HOST', output)
        self.assertIn('Set-VMProcessor', output)

    def test_server_routes_to_separate_host(self):
        """
        GIVEN the Windows prerequisites fixtures used by this case.
        WHEN self.diagnose() runs.
        THEN 'Windows Server layout' appears in output and 'wsl --install' is absent
          from output.
        """
        output = self.diagnose(facts={'server': True}, responses=[(1, '')])
        self.assertIn('Windows Server layout', output)
        self.assertNotIn('wsl --install', output)

    def test_physical_machine_has_no_nested_instructions(self):
        """
        GIVEN the Windows prerequisites fixtures used by this case.
        WHEN self.diagnose() runs.
        THEN physical machine has no nested instructions.
        """
        output = self.diagnose(facts={'build': 26100, 'virtualization': True, 'vm': False},
                               responses=[(1, ''), (0, 'WSL version: 2.5.1'), (0, '')])
        self.assertNotIn('Set-VMProcessor', output)
        self.assertNotIn('wsl --update', output)

    def test_probe_timeout_is_unknown(self):
        """
        GIVEN the Windows prerequisites fixtures used by this case.
        WHEN checks.probe() runs.
        THEN probe timeout is unknown.
        """
        with patch.object(checks.subprocess, 'run', side_effect=checks.subprocess.TimeoutExpired('wsl', 20)):
            self.assertEqual(checks.probe(['wsl']), (None, ''))
