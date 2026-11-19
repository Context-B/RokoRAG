# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from scripts import restart


class RestartTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('scripts.deployment.installation_paths.installation_directory',
                                side_effect=lambda name: directory / name))
        guard = patch.object(restart, 'verify_installation_engine')
        guard.start()
        self.addCleanup(guard.stop)

    def test_menu_selects_service_and_reprompts_for_invalid_input(self):
        """
        GIVEN the restart case configured with names.
        WHEN restart.choose_services() runs.
        THEN menu selects service and reprompts for invalid input.
        """
        names = ['rokorag_console', 'rokorag_docling']
        with patch('builtins.input', side_effect=['x', '4', '2']):
            self.assertEqual(restart.choose_services(names, 'rokorag'), ['rokorag_docling'])

    def test_all_requires_confirmation_and_exit_does_nothing(self):
        """
        GIVEN the restart case configured with names.
        WHEN restart.choose_services() runs.
        THEN all requires confirmation and exit does nothing.
        """
        names = ['rokorag_console', 'rokorag_docling']
        with patch('builtins.input', side_effect=['3', 'no']):
            self.assertEqual(restart.choose_services(names, 'rokorag'), [])
        with patch('builtins.input', side_effect=['3', 'yes']):
            self.assertEqual(restart.choose_services(names, 'rokorag'), names)
        with patch('builtins.input', return_value='0'):
            self.assertEqual(restart.choose_services(names, 'rokorag'), [])

    def test_list_excludes_one_time_and_zero_replica_services(self):
        """
        GIVEN the restart case configured with docker.
        WHEN restart.restartable_services() runs.
        THEN restart.restartable_services() equals ['rokorag_console',
          'rokorag_docling'] and docker.run receives the expected call.
        """
        docker = Mock()
        docker.run.return_value = '\n'.join([
            'rokorag_docling', 'rokorag_console', 'rokorag_one-time-db-migrate', 'rokorag_disabled'])
        docker.services.return_value = {
            name: {'Spec': {'Labels': {'com.docker.stack.namespace': 'rokorag'},
                            'Mode': {'Replicated': {'Replicas': count}}}}
            for name, count in [('rokorag_docling', 2), ('rokorag_console', 1),
                                ('rokorag_one-time-db-migrate', 1), ('rokorag_disabled', 0)]}
        self.assertEqual(restart.restartable_services(docker, 'rokorag'),
                         ['rokorag_console', 'rokorag_docling'])
        docker.run.assert_called_once_with('service', 'ls', '--filter',
            'label=com.docker.stack.namespace=rokorag', '--format', '{{.Name}}')

    def test_selected_service_uses_saved_context_and_force_update(self):
        """
        GIVEN the restart case configured with docker.
        WHEN restart.main() runs.
        THEN selected service uses saved context and force update.
        """
        docker = Mock()
        with patch.object(restart, 'read_settings', return_value={
                'docker_context': 'rokorag-wsl', 'stack': 'rokorag'}), \
             patch.object(restart, 'Docker', return_value=docker) as constructor, \
             patch.object(restart, 'restartable_services', return_value=['rokorag_docling']), \
             patch.object(restart, 'choose_services', return_value=['rokorag_docling']), \
             patch.object(restart, 'wait_services') as wait:
            self.assertEqual(restart.main(['--config', 'saved.json']), 0)
        constructor.assert_called_once_with({'docker_context':'rokorag-wsl','stack':'rokorag'})
        docker.run.assert_called_once_with('service', 'update', '--force',
                                           '--detach=true', 'rokorag_docling')
        wait.assert_called_once_with(docker, ['rokorag_docling'], 600)

    def test_all_stops_on_first_failed_service(self):
        """
        GIVEN the restart case configured with docker.
        WHEN restart.main() runs.
        THEN all stops on first failed service.
        """
        docker = Mock()
        with patch.object(restart, 'read_settings', return_value={
                'docker_context': 'rokorag-wsl', 'stack': 'rokorag'}), \
             patch.object(restart, 'Docker', return_value=docker), \
             patch.object(restart, 'restartable_services', return_value=['rokorag_console', 'rokorag_docling']), \
             patch.object(restart, 'choose_services', return_value=['rokorag_console', 'rokorag_docling']), \
             patch.object(restart, 'wait_services', side_effect=restart.DeploymentError('rokorag_console: paused')):
            self.assertEqual(restart.main([]), 1)
        self.assertEqual(docker.run.call_args_list, [
            call('service', 'update', '--force', '--detach=true', 'rokorag_console')])


if __name__ == '__main__':
    unittest.main()
