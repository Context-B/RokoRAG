# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import deploy as command_line
from scripts.deployment import docker_operations as deploy
from deployment.swarm import gpu

DEVICE = 'GPU-ae286284-0c32-18a6-b461-92b71d87ed68'


class GpuSelectionTests(unittest.TestCase):
    def setUp(self):
        from scripts.deployment.deploy_workflow import DeploymentWorkflow
        from scripts.deployment.workflow import run
        patcher = patch.object(DeploymentWorkflow, 'run', lambda flow: run(flow.steps()).exit_code)
        patcher.start()
        self.addCleanup(patcher.stop)
        for method in ('connection', 'swarm_ready'):
            patcher = patch.object(DeploymentWorkflow, method, lambda flow: setattr(flow, 'docker', deploy.Docker(flow.choices.config)))
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_gpu_question_reprompts_on_invalid_input(self):
        """
        GIVEN an available GPU and three answers outside the accepted single-letter
          choices.
        WHEN the operator eventually declines GPU use.
        THEN the prompt repeats for each invalid answer and the saved Docling GPU is
          cleared.
        """
        docker = Mock()
        with patch.object(gpu, 'verify_runtime_configuration'), \
                patch.object(gpu, 'discover', return_value=[(DEVICE, 'RTX 3090', 24576)]), \
                patch('builtins.input', side_effect=['yes', 'no', 'invalid', 'N']) as prompt:
            result = gpu.configure(docker, {})
        self.assertEqual(4, prompt.call_count)
        self.assertEqual('', result['DOCLING_GPU_UUID'])
        docker.run.assert_not_called()

    def test_blank_gpu_answer_uses_cpu(self):
        """
        GIVEN a saved GPU and a discoverable NVIDIA device.
        WHEN the operator accepts the blank default at the GPU prompt.
        THEN the effective selection clears the Docling GPU so work uses the CPU.
        """
        docker = Mock()
        with patch.object(gpu, 'verify_runtime_configuration'), \
                patch.object(gpu, 'discover', return_value=[(DEVICE, 'RTX 3090', 24576)]), \
                patch('builtins.input', return_value=''):
            self.assertEqual(gpu.configure(docker, {'DOCLING_GPU_UUID': DEVICE})['DOCLING_GPU_UUID'], '')
        docker.run.assert_not_called()

    def test_docling_requires_swarm_runtime_and_available_device(self):
        """
        GIVEN Docker hosts with different default runtimes and device inventories.
        WHEN Docling's GPU runtime is checked.
        THEN the check requires the NVIDIA default runtime and an available device.
        """
        docker = Mock()
        docker.run.side_effect = ['{"nvidia": {}}', 'runc']
        with self.assertRaisesRegex(ValueError, 'default runtime'):
            gpu.verify_gpu_runtime(docker, DEVICE)
        docker.run.side_effect = lambda *args: '{"nvidia": {}}' if 'Runtimes' in args[-1] else 'nvidia'
        with patch.object(gpu, 'discover', return_value=[]):
            with self.assertRaisesRegex(gpu.GpuUnavailable, 'No NVIDIA GPUs'):
                gpu.verify_gpu_runtime(docker, DEVICE)
        with patch.object(gpu, 'discover', return_value=[(DEVICE, 'RTX 3090', 24576)]):
            gpu.verify_gpu_runtime(docker, DEVICE)
    def test_declining_gpu_clears_choices_after_discovery(self):
        """
        GIVEN saved GPU settings and a successfully discovered device.
        WHEN the operator declines GPU use with each supported negative answer.
        THEN the returned settings clear the device selections and the original input
          stays intact.
        """
        for answer in ('n', 'N', ''):
            with self.subTest(answer=answer), patch.object(gpu, 'verify_runtime_configuration'), \
                    patch.object(gpu, 'discover', return_value=[(DEVICE, 'RTX 3090', 24576)]) as discover, \
                    patch('builtins.input', return_value=answer):
                docker = Mock()
                settings = {'DOCLING_GPU_UUID': DEVICE, 'FASTEMBED_GPU_UUID': DEVICE, 'other': 'value'}
                self.assertEqual(gpu.configure(docker, settings),
                                 {**settings, 'DOCLING_GPU_UUID': '', 'FASTEMBED_GPU_UUID': ''})
                docker.run.assert_not_called()
                discover.assert_called_once_with(docker)
                self.assertEqual(settings['DOCLING_GPU_UUID'], DEVICE)

    def test_missing_runtime_stops_before_discovery(self):
        """
        GIVEN a target Docker engine without the NVIDIA runtime.
        WHEN the operator enters GPU configuration.
        THEN setup explains the toolkit requirement before device discovery or any
          configuration prompt.
        """
        docker = Mock()
        docker.run.return_value = '{"runc": {}}'
        with patch('builtins.input') as prompt, patch.object(gpu, 'discover') as discover:
            with self.assertRaisesRegex(ValueError, 'Install NVIDIA Container Toolkit'):
                gpu.configure(docker, {})
            discover.assert_not_called()
            prompt.assert_not_called()

    def test_no_devices_skips_configuration_prompt(self):
        """
        GIVEN a Docker engine with the required runtime and an empty device inventory.
        WHEN GPU configuration begins.
        THEN it explains that no NVIDIA GPUs are available and never prompts for a
          selection.
        """
        with patch('builtins.input') as prompt, patch.object(gpu, 'verify_runtime_configuration'), \
                patch.object(gpu, 'discover', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'No NVIDIA GPUs found'):
                gpu.configure(Mock(), {})
            prompt.assert_not_called()

    def test_detection_precedes_prompt_and_inventory_is_reused(self):
        """
        GIVEN an engine that can discover one supported GPU.
        WHEN interactive configuration starts.
        THEN runtime verification and discovery happen before the question, and
          selection reuses the discovered inventory.
        """
        docker = Mock()
        events = []
        def probe(_docker):
            events.append('discover')
            return [(DEVICE, 'RTX 3090', 24576)]
        def answer(_prompt):
            self.assertEqual(events, ['runtime', 'discover'])
            return 'y'
        with patch.object(gpu, 'verify_runtime_configuration', side_effect=lambda _: events.append('runtime')), \
                patch.object(gpu, 'discover', side_effect=probe) as discover, \
                patch('builtins.input', side_effect=answer), patch.object(gpu, 'select', return_value={}) as select:
            gpu.configure(docker, {})
        discover.assert_called_once_with(docker)
        select.assert_called_once_with({}, [(DEVICE, 'RTX 3090', 24576)])

    def test_discovery_failure_preserves_choices(self):
        """
        GIVEN a saved Docling GPU and a failed device probe.
        WHEN interactive configuration tries to discover devices.
        THEN the error reaches the caller and the saved selection is preserved.
        """
        settings = {'DOCLING_GPU_UUID': DEVICE}
        with patch.object(gpu, 'discover', side_effect=ValueError('unavailable')), \
                patch.object(gpu, 'verify_runtime_configuration'), patch('builtins.input', return_value='y'):
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                gpu.configure(Mock(), settings)
            self.assertEqual(settings, {'DOCLING_GPU_UUID': DEVICE})

    def test_update_prompts_and_saves_but_unattended_keeps_choices(self):
        """
        GIVEN an existing deployment with saved GPU settings.
        WHEN an update is attempted once with an operator and once unattended.
        THEN only the interactive update invokes GPU configuration and saves changed
          choices.
        """
        for unattended in (False, True):
            with self.subTest(unattended=unattended), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'settings.json'
                state = Path(directory) / 'state.json'
                document = json.loads(deploy.DEFAULT_CONFIG.read_text())
                document['native_agent'] = False
                document['settings']['NATIVE_AGENT_CLIENT_MODE'] = 'logging'
                document['settings']['MCP_ENABLED'] = 'false'
                document['settings']['STACK_NAME'] = document['stack']
                document['settings']['DOCLING_AUDIO_ENABLED'] = 'false'
                path.write_text(json.dumps(document))
                deploy.save_state(state, document)
                choices = {**document['settings'], 'DOCLING_GPU_UUID': DEVICE, 'FASTEMBED_GPU_UUID': ''}
                with patch.object(deploy, 'state_path', return_value=state), \
                        patch.object(deploy, 'choose_chat_identity', return_value='native_single_user'), \
                        patch.object(deploy, 'confirm_continue', return_value=True), \
                        patch('builtins.input', return_value='n'), \
                        patch.object(gpu, 'configure', return_value=choices) as configure, \
                        patch('deployment.swarm.concurrency.configure', side_effect=lambda s: s), \
                        patch.object(gpu, 'deployment_settings', side_effect=lambda _docker, settings: settings), \
                        patch.object(deploy, 'render', side_effect=deploy.DeploymentError('stop before deployment')):
                    self.assertEqual(command_line.deployment_command(['update', '--config', str(path)] + (['--yes'] if unattended else [])), 1)
                saved = deploy.read_settings(path)['settings']
                if unattended:
                    configure.assert_not_called()
                    self.assertEqual(saved, document['settings'])
                else:
                    configure.assert_called_once()
                    self.assertEqual(saved, choices)

    def test_discovery_uses_target_engine_and_cleans_probe(self):
        """
        GIVEN a deployment targeting a named remote Docker context.
        WHEN GPU discovery runs the probe.
        THEN the probe uses the target engine and its container is removed afterward.
        """
        docker = deploy.Docker('remote-server')
        with patch.object(gpu.subprocess, 'run', return_value=Mock(
                returncode=0, stdout=f'{DEVICE}, RTX 3090, 24576\n')) as run:
            self.assertEqual(gpu.discover(docker), [(DEVICE, 'RTX 3090', 24576)])
        self.assertEqual(run.call_args_list[0].args[0][:3], ['docker', '--context', 'remote-server'])
        self.assertIn('--gpus', run.call_args_list[0].args[0])
        self.assertEqual(run.call_args_list[1].args[0][3:5], ['rm', '-f'])

    @patch('scripts.deployment.export_manager.Manager', **{'return_value.provision_storage.return_value': True})
    def test_update_cpu_opt_out_and_unattended_gpu_fallback(self, _storage):
        """
        GIVEN a deployment with saved GPU choices and unavailable GPU integration.
        WHEN an operator opts out or an unattended update prepares the stack.
        THEN the deployment uses CPU settings and preserves saved selections on
          unattended fallback.
        """
        for mode in ('decline', 'saved_cpu', 'missing_runtime', 'missing_gpu'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'settings.json'
                state = Path(directory) / 'state.json'
                document = json.loads(deploy.DEFAULT_CONFIG.read_text())
                document['native_agent'] = False
                document['settings'].update(NATIVE_AGENT_CLIENT_MODE='logging', MCP_ENABLED='false',
                                            STACK_NAME=document['stack'], DOCLING_AUDIO_ENABLED='false',
                                            DOCLING_GPU_UUID='' if mode == 'saved_cpu' else DEVICE,
                                            FASTEMBED_GPU_UUID='')
                path.write_text(json.dumps(document))
                deploy.save_state(state, document)
                docker = Mock()
                docker.run.side_effect = lambda *args: (
                    ('{}' if mode == 'missing_runtime' else '{"nvidia": {}}')
                    if 'Runtimes' in args[-1] else 'nvidia')
                with patch.object(deploy, 'state_path', return_value=state), \
                        patch.object(deploy, 'choose_chat_identity', return_value='native_single_user'), \
                        patch.object(deploy, 'Docker', return_value=docker), \
                        patch.object(deploy, 'confirm_continue', return_value=True), \
                        patch('builtins.input', return_value='n') as prompt, \
                        patch('deployment.swarm.concurrency.configure', side_effect=lambda s: s), \
                        patch.object(gpu, 'discover', return_value=[(DEVICE, 'RTX 3090', 24576)] if mode == 'decline' else []) as discover, \
                        patch.object(deploy, 'render',
                                     side_effect=deploy.DeploymentError('stop before deployment')) as prepare:
                    self.assertEqual(command_line.deployment_command(['update', '--config', str(path)] +
                                                ([] if mode == 'decline' else ['--yes'])), 1)
                saved = deploy.read_settings(path)['settings']
                prepare.assert_called_once()
                if mode == 'saved_cpu':
                    docker.run.assert_not_called()
                    discover.assert_not_called()
                    self.assertEqual(saved['DOCLING_GPU_UUID'], '')
                elif mode == 'decline':
                    discover.assert_called_once_with(docker)
                    self.assertEqual([c.args[0] for c in prompt.call_args_list],
                                     ['Enable Docling audio transcription? [y/N]: ', 'Configure local GPUs? [y/N]: '])
                    self.assertEqual(saved['DOCLING_GPU_UUID'], '')
                else:
                    self.assertEqual(saved, document['settings'])
                    self.assertEqual(prepare.call_args.args[0]['settings']['DOCLING_GPU_UUID'], '')
                stack, builds, _ = deploy.render(prepare.call_args.args[0])
                for service in ('docling', 'fastembed'):
                    self.assertEqual(stack['services'][service]['environment'][service.upper() + '_DEVICE'], 'cpu')
                self.assertEqual(builds['fastembed']['args']['FASTEMBED_EXTRA'], 'fastembed-service')
                if mode != 'decline':
                    prompt.assert_not_called()

    def test_missing_integration_falls_back_without_erasing_saved_uuid(self):
        """
        GIVEN saved GPU UUIDs and an engine missing the required NVIDIA integration.
        WHEN deployment calculates its effective settings.
        THEN both services use CPU settings and the saved device preference is retained.
        """
        docker = Mock()
        docker.run.return_value = '{"runc": {}}'
        settings = {'DOCLING_GPU_UUID': DEVICE, 'FASTEMBED_GPU_UUID': DEVICE}
        with patch.object(gpu, 'discover') as discover:
            effective = gpu.deployment_settings(docker, settings)
        self.assertEqual(effective, {'DOCLING_GPU_UUID': '', 'FASTEMBED_GPU_UUID': ''})
        self.assertEqual(settings['DOCLING_GPU_UUID'], DEVICE)
        discover.assert_not_called()

    def test_missing_uuid_still_fails_with_usable_gpu_integration(self):
        """
        GIVEN a working NVIDIA runtime whose inventory lacks the saved UUID.
        WHEN deployment resolves the requested GPU.
        THEN the missing selected device raises an explicit configuration error.
        """
        docker = Mock()
        docker.run.side_effect = ['{"nvidia": {}}', 'nvidia']
        with patch.object(gpu, 'discover', return_value=[('GPU-00000000-0000-0000-0000-000000000000', 'other', 8192)]):
            with self.assertRaisesRegex(ValueError, 'selected GPU UUID is unavailable'):
                gpu.deployment_settings(docker, {'DOCLING_GPU_UUID': DEVICE})

    def test_probe_image_failure_does_not_masquerade_as_missing_gpu(self):
        """
        GIVEN a failed attempt to start the GPU discovery image.
        WHEN discovery handles the engine error.
        THEN it reports a failed probe so an image error cannot quietly trigger CPU
          fallback.
        """
        with patch.object(gpu.subprocess, 'run', side_effect=[
                Mock(returncode=1, stderr='pull access denied', stdout=''), Mock()]):
            with self.assertRaisesRegex(ValueError, 'GPU discovery failed'):
                gpu.discover(deploy.Docker('test'))

    def test_probe_without_nvidia_device_uses_cpu(self):
        """
        GIVEN a configured NVIDIA runtime whose probe finds no usable NVIDIA device.
        WHEN deployment calculates its effective settings.
        THEN Docling falls back to CPU while the saved GPU preference is preserved.
        """
        docker = Mock()
        docker.prefix = ['docker', '--context', 'test']
        docker.run.side_effect = ['{"nvidia": {}}', 'nvidia']
        settings = {'DOCLING_GPU_UUID': DEVICE}
        with patch.object(gpu.subprocess, 'run', side_effect=[
                Mock(returncode=1, stderr='could not select device driver "" with capabilities: [[gpu]]', stdout=''),
                Mock()]):
            self.assertEqual(gpu.deployment_settings(docker, settings)['DOCLING_GPU_UUID'], '')
        self.assertEqual(settings['DOCLING_GPU_UUID'], DEVICE)

    def test_gpu_command_reports_missing_integration_without_changing_choices(self):
        """
        GIVEN a saved GPU choice and an unavailable runtime.
        WHEN the operator runs the standalone GPU configuration command.
        THEN the command handles unavailability and preserves the saved configuration.
        """
        document = json.loads(deploy.DEFAULT_CONFIG.read_text())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            path.write_text(json.dumps(document))
            with patch.object(gpu, 'configure', side_effect=gpu.GpuUnavailable('runtime missing')):
                self.assertEqual(command_line.deployment_command(['gpu', '--config', str(path)]), 0)
            self.assertEqual(json.loads(path.read_text()), document)

    def test_timeout_cleans_probe(self):
        """
        GIVEN a GPU discovery subprocess that exceeds its deadline.
        WHEN discovery handles the timeout.
        THEN it reports the timeout and attempts to remove the probe container.
        """
        with patch.object(gpu.subprocess, 'run', side_effect=[
                subprocess.TimeoutExpired('docker', 120), Mock()]) as run:
            with self.assertRaisesRegex(ValueError, 'timed out'):
                gpu.discover(deploy.Docker('test'))
            self.assertEqual(run.call_count, 2)

    def test_selection_shares_gpu_and_preserves_other_settings(self):
        """
        GIVEN one discovered GPU and existing unrelated settings.
        WHEN the operator selects that GPU for both Docling and FastEmbed.
        THEN the services share the device and the original settings mapping stays
          intact.
        """
        settings = {'unrelated': 'value'}
        with patch('builtins.input', side_effect=['invalid', '1', '1']):
            result = gpu.select(settings, [(DEVICE, 'RTX 3090', 24576)])
        self.assertEqual(result, {**settings, 'DOCLING_GPU_UUID': DEVICE, 'FASTEMBED_GPU_UUID': DEVICE})
        self.assertEqual(settings, {'unrelated': 'value'})

    def test_missing_saved_gpu_requires_selection(self):
        """
        GIVEN a saved UUID that does not appear in the current GPU inventory.
        WHEN the operator chooses the CPU options.
        THEN both service selections clear the stale device.
        """
        with patch('builtins.input', side_effect=['', '0', '']):
            result = gpu.select({'DOCLING_GPU_UUID': DEVICE}, [])
        self.assertEqual(result['DOCLING_GPU_UUID'], '')
        self.assertEqual(result['FASTEMBED_GPU_UUID'], '')

    def test_command_saves_choices_without_deploying(self):
        """
        GIVEN an operator selecting a Docling GPU and CPU-only FastEmbed.
        WHEN the standalone GPU settings command completes.
        THEN it saves the choices and existing configuration guidance without preparing
          a deployment.
        """
        document = json.loads(deploy.DEFAULT_CONFIG.read_text())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            path.write_text(json.dumps(document))
            with patch.object(gpu, 'discover', return_value=[(DEVICE, 'RTX 3090', 24576)]), \
                    patch.object(gpu, 'verify_runtime_configuration'), \
                    patch('builtins.input', side_effect=['invalid', 'y', '1', '0']), patch.object(deploy, 'render') as render:
                self.assertEqual(command_line.deployment_command(['gpu', '--config', str(path)]), 0)
            saved = deploy.read_settings(path)
            self.assertEqual(saved['settings']['DOCLING_GPU_UUID'], DEVICE)
            self.assertEqual(saved['settings']['FASTEMBED_GPU_UUID'], '')
            render.assert_not_called()
            self.assertEqual(json.loads(path.read_text()).get('_instructions'), document.get('_instructions'))
