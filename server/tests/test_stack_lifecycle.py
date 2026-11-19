# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from scripts import start, stop
from scripts.deployment import docker_operations
from scripts.stack_lifecycle import reject_running_compose_services, remove_stack


def service(name: str, replicas: int = 1) -> dict:
    return {'Spec': {'Labels': {'com.docker.stack.namespace': 'rokorag'},
                     'Mode': {'Replicated': {'Replicas': replicas}}, 'Name': name}}


class StackLifecycleTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('scripts.deployment.installation_paths.installation_directory',
                                side_effect=lambda name: directory / name))

    def test_stop_menu_supports_both_modes_and_exit(self):
        """
        GIVEN the stack lifecycle fixtures used by this case.
        WHEN stop.choose_mode() runs.
        THEN stop menu supports both modes and exit.
        """
        with patch('builtins.input', side_effect=['x', '1']):
            self.assertEqual(stop.choose_mode(), 'scale')
        with patch('builtins.input', return_value='2'):
            self.assertEqual(stop.choose_mode(), 'remove')
        with patch('builtins.input', return_value='0'):
            self.assertIsNone(stop.choose_mode())

    def test_scale_stops_only_runtime_services(self):
        """
        GIVEN the stack lifecycle case configured with docker and names.
        WHEN stop.main() runs.
        THEN scale stops only runtime services.
        """
        docker = Mock()
        names = {'rokorag_docling': service('rokorag_docling'),
                 'rokorag_one-time-db-migrate': service('rokorag_one-time-db-migrate')}
        with patch.object(stop, 'read_settings', return_value={
                'docker_context': 'rokorag-wsl', 'stack': 'rokorag'}), \
             patch.object(stop, 'Docker', return_value=docker), \
             patch.object(stop, 'stack_services', return_value=names), \
             patch.object(stop, 'reject_running_compose_services'), \
             patch.object(stop, 'wait_for_stack_stop') as wait:
            with patch('scripts.deployment.lifecycle_state.remember') as remember:
                self.assertEqual(stop.main(['--mode', 'scale', '--yes']), 0)
                remember.assert_called_once()
        docker.run.assert_called_once_with('service', 'scale', '--detach=true', 'rokorag_docling=0')
        wait.assert_called_once_with(docker, 'rokorag', 600, removed=False)

    def test_remove_waits_for_stack_removal(self):
        """
        GIVEN the stack lifecycle case configured with docker and order.
        WHEN stop.main() runs.
        THEN remove waits for stack removal.
        """
        docker = Mock()
        order = []
        docker.run.side_effect = lambda *args, **kwargs: order.append('remove') or ''
        with patch.object(stop, 'read_settings', return_value={
                'docker_context': 'rokorag-wsl', 'stack': 'rokorag'}), \
             patch.object(stop, 'Docker', return_value=docker), \
             patch.object(stop, 'stack_services', return_value={'rokorag_docling': service('rokorag_docling')}), \
             patch.object(stop, 'reject_running_compose_services'), \
             patch.object(stop, 'remove_stack', side_effect=lambda *a, **k: order.append('remove-and-wait')) as remove:
            self.assertEqual(stop.main(['--mode', 'remove', '--yes']), 0)
        self.assertEqual(order, ['remove-and-wait'])
        remove.assert_called_once_with(docker, 'rokorag', 600)

    def test_remove_cleans_initializer_and_retries_leftover_network(self):
        """
        GIVEN the stack lifecycle case configured with docker and attempts.
        WHEN call() runs.
        THEN remove cleans initializer and retries leftover network.
        """
        docker = Mock()
        docker.inspect.return_value = {'Spec': {'Name': 'rokorag_native_initialize',
            'Labels': {'rokorag.pairing': 'rokorag'}, 'Mode': {'ReplicatedJob': {}}}}
        attempts = []
        def run(*args, **kwargs):
            if args[:2] == ('network', 'ls'):
                return 'leftover-network' if len(attempts) < 2 else ''
            if args[:2] == ('stack', 'rm'):
                attempts.append(args)
                if len(attempts) == 1:
                    raise docker_operations.DeploymentError('network in use')
            return ''
        docker.run.side_effect = run
        with patch('scripts.stack_lifecycle.time.sleep'):
            remove_stack(docker, 'rokorag', 30)
        self.assertEqual(docker.run.call_args_list[0], call('service', 'rm', 'rokorag_native_initialize'))
        self.assertEqual(len(attempts), 2)
        self.assertFalse(any(c.args[:2] == ('volume', 'rm') for c in docker.run.call_args_list))

    def test_remove_rejects_unrelated_initializer(self):
        """
        GIVEN the stack lifecycle case configured with docker.
        WHEN remove_stack() runs.
        THEN remove rejects unrelated initializer.
        """
        docker = Mock()
        docker.inspect.return_value = {'Spec': {'Name': 'rokorag_native_initialize',
            'Labels': {'rokorag.pairing': 'other'}, 'Mode': {'ReplicatedJob': {}}}}
        with self.assertRaisesRegex(docker_operations.DeploymentError, 'nothing was removed'):
            remove_stack(docker, 'rokorag', 30)
        docker.run.assert_not_called()

    def test_remove_reports_persistent_blocker(self):
        """
        GIVEN the stack lifecycle case configured with docker.
        WHEN remove_stack() runs.
        THEN remove reports persistent blocker.
        """
        docker = Mock()
        docker.inspect.return_value = None
        docker.run.side_effect = lambda *a, **k: 'network-id' if a[:2] == ('network', 'ls') else ''
        with patch('scripts.stack_lifecycle.time.monotonic', side_effect=[0, 0, 0, 2]), \
             patch('scripts.stack_lifecycle.time.sleep'), \
             self.assertRaisesRegex(docker_operations.DeploymentError, 'network-id'):
            remove_stack(docker, 'rokorag', 1)

    def test_running_compose_service_prevents_partial_stop(self):
        """
        GIVEN the stack lifecycle case configured with docker.
        WHEN reject_running_compose_services() runs.
        THEN running compose service prevents partial stop.
        """
        docker = Mock()
        docker.run.return_value = 'container-id'
        with self.assertRaisesRegex(docker_operations.DeploymentError, 'Another Compose service'):
            reject_running_compose_services(docker, 'rokorag')
        self.assertTrue(all(c.args[:2] == ('ps', '-q') for c in docker.run.call_args_list))

    def test_no_running_compose_services_allows_stop(self):
        """
        GIVEN the stack lifecycle case configured with docker.
        WHEN reject_running_compose_services() runs.
        THEN no running compose services allows stop.
        """
        docker = Mock()
        docker.run.return_value = ''
        reject_running_compose_services(docker, 'customer')
        docker.run.assert_has_calls([
            call('ps', '-q', '--filter', 'label=com.docker.compose.project=customer'),
            call('ps', '-q', '--filter', 'label=com.docker.compose.project=customer-signoz')])

    def test_start_restores_replicas_without_deployer_or_questions(self):
        """
        GIVEN the stack lifecycle case configured with docker.
        WHEN start.main() runs.
        THEN start restores replicas without deployer or questions.
        """
        docker = Mock()
        with patch.object(start, 'read_settings', return_value={
                'docker_context': 'rokorag-wsl', 'stack': 'rokorag', 'native_agent': True}), \
             patch.object(start, 'state_path', return_value=Path(__file__)), \
             patch.object(start, 'Docker', return_value=docker), \
             patch.object(start.docker_operations, 'verify_installation_engine'), \
             patch.object(start, 'stack_services', return_value={}), \
             patch.object(start, 'restore', return_value=['rokorag_console']) as restore, \
             patch.object(start, 'stop_record_path') as record, \
             patch.object(start.docker_operations, 'wait_services') as wait, \
             patch.object(start.docker_operations, 'verify_native') as native, \
             patch.object(start.docker_operations, 'execute', side_effect=AssertionError('No deployment on start')), \
             patch('builtins.input', side_effect=AssertionError('No questions on start')):
            self.assertEqual(start.main(['--config', 'saved.json']), 0)
        restore.assert_called_once()
        wait.assert_called_once_with(docker, ['rokorag_console'], 900)
        native.assert_called_once()
        record.return_value.unlink.assert_called_once_with(missing_ok=True)

    def test_deployer_detects_removed_and_zero_replica_services(self):
        """
        GIVEN the stack lifecycle case configured with stack and docker.
        WHEN docker_operations.live_services_match() runs.
        THEN deployer detects removed and zero replica services.
        """
        config = {'stack': 'rokorag'}
        stack = {'services': {'docling': {'deploy': {'replicas': 1}},
                              'indexing-worker': {'deploy': {'replicas': 8}}}}
        docker = Mock()
        docker.services.return_value = {}
        self.assertFalse(docker_operations.live_services_match(docker, config, stack))
        docker.services.return_value = {
            'rokorag_docling': service('rokorag_docling', 0),
            'rokorag_indexing-worker': service('rokorag_indexing-worker', 0)}
        self.assertFalse(docker_operations.live_services_match(docker, config, stack))
        docker.services.return_value = {
            'rokorag_docling': service('rokorag_docling', 1),
            'rokorag_indexing-worker': service('rokorag_indexing-worker', 8)}
        self.assertTrue(docker_operations.live_services_match(docker, config, stack))

    def test_deploy_subset_restores_scaled_service_with_same_fingerprint(self):
        """
        GIVEN stack lifecycle with same fingerprint.
        WHEN docker_operations.deploy_subset() runs.
        THEN deploy subset restores scaled service with same fingerprint.
        """
        docker = Mock()
        docker.services.return_value = {'rokorag_docling': service('rokorag_docling', 0)}
        stack = {'services': {'docling': {'deploy': {'replicas': 1}}}}
        config = {'stack': 'rokorag', 'service_fingerprints': {
            'docling': docker_operations.digest(json.dumps(stack['services']['docling'], sort_keys=True))}}
        with patch.object(docker_operations, 'wait_services'):
            docker_operations.deploy_subset(docker, config, stack, ['docling'], 1)
        self.assertEqual(docker.run.call_args.args[:2], ('stack', 'deploy'))
        self.assertIn('--with-registry-auth', docker.run.call_args.args)

    def test_private_registry_credentials_passed_to_jobs(self):
        """
        GIVEN the stack lifecycle case configured with docker and stack.
        WHEN docker_operations.run_job() runs.
        THEN '--with-registry-auth' appears in docker.run.call_args.args.
        """
        docker = Mock()
        docker.inspect.return_value = None
        stack = {'services': {'one-time-db-migrate': {
            'image': 'registry.test:5000/team/migrate@sha256:' + 'a' * 64, 'deploy': {}}}}
        with patch.object(docker_operations, 'wait_services'):
            docker_operations.run_job(docker, {'stack': 'rokorag', 'completed_jobs': {}},
                                      stack, 'one-time-db-migrate', 1)
        self.assertIn('--with-registry-auth', docker.run.call_args.args)


if __name__ == '__main__':
    unittest.main()
