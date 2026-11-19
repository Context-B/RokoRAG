# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import contextlib
import io
import json
import unittest
from unittest.mock import Mock, patch

from deployment.swarm.readiness import ensure_swarm
from scripts.deployment.docker_operations import DeploymentError


def info(state='active', manager=True, platform='linux'):
    return json.dumps({'OSType': platform, 'Swarm': {'LocalNodeState': state, 'ControlAvailable': manager}})


class SwarmReadinessTests(unittest.TestCase):
    def test_ready_manager_needs_no_prompt_or_mutation(self):
        """
        GIVEN the swarm readiness case configured with docker.
        WHEN ensure_swarm() runs.
        THEN prompt receives no calls and docker.run receives the expected call.
        """
        docker = Mock()
        docker.run.return_value = info()
        with patch('builtins.input') as prompt:
            ensure_swarm(docker)
        prompt.assert_not_called()
        docker.run.assert_called_once_with('info', '--format', '{{json .}}')

    def test_confirmed_creation_rechecks_and_does_not_print_join_token(self):
        """
        GIVEN the swarm readiness fixtures used by this case.
        WHEN ensure_swarm() runs.
        THEN confirmed creation rechecks and does not print join token.
        """
        for unattended in (False, True):
            docker = Mock()
            docker.run.side_effect = [info('inactive', False), 'secret join token', info()]
            output = io.StringIO()
            with patch('builtins.input', return_value='yes') as prompt, contextlib.redirect_stdout(output):
                ensure_swarm(docker, assume_yes=unattended)
            self.assertEqual([c.args for c in docker.run.call_args_list], [
                ('info', '--format', '{{json .}}'), ('swarm', 'init'), ('info', '--format', '{{json .}}')])
            self.assertNotIn('secret join token', output.getvalue())
            self.assertEqual(prompt.call_count, 0 if unattended else 1)

    def test_decline_or_missing_input_never_initializes(self):
        """
        GIVEN the swarm readiness fixtures used by this case.
        WHEN info() runs.
        THEN DeploymentError is raised and docker.run.call_count equals 1.
        """
        for answer in ('', 'no', EOFError()):
            docker = Mock()
            docker.run.return_value = info('inactive', False)
            with patch('builtins.input', side_effect=[answer]), self.assertRaises(DeploymentError):
                ensure_swarm(docker)
            self.assertEqual(docker.run.call_count, 1)

    def test_other_states_and_windows_never_offer_creation(self):
        """
        GIVEN the swarm readiness fixtures used by this case.
        WHEN info() runs.
        THEN prompt receives no calls and docker.run.call_count equals 1.
        """
        for payload, message in ((info('locked', False), 'locked'), (info('active', False), 'worker'),
                                 (info('pending', False), 'not ready'), (info(platform='windows'), 'Linux'),
                                 (json.dumps({'ServerErrors': ['unavailable']}), 'server information')):
            docker = Mock()
            docker.run.return_value = payload
            with patch('builtins.input') as prompt, self.assertRaisesRegex(DeploymentError, message):
                ensure_swarm(docker)
            prompt.assert_not_called()
            self.assertEqual(docker.run.call_count, 1)

    def test_unreachable_engine_does_not_initialize(self):
        """
        GIVEN the swarm readiness case configured with docker.
        WHEN ensure_swarm() runs.
        THEN unreachable engine does not initialize.
        """
        docker = Mock()
        docker.run.side_effect = DeploymentError('connection failed')
        with self.assertRaisesRegex(DeploymentError, 'Cannot reach'):
            ensure_swarm(docker)
        self.assertEqual(docker.run.call_count, 1)

    def test_initialization_failure_or_unready_result_stops(self):
        """
        GIVEN the swarm readiness fixtures used by this case.
        WHEN info() runs.
        THEN initialization failure or unready result stops.
        """
        for results in ([info('inactive', False), DeploymentError('init error')],
                        [info('inactive', False), 'created', info('inactive', False)]):
            docker = Mock()
            docker.run.side_effect = results
            with self.assertRaises(DeploymentError):
                ensure_swarm(docker, assume_yes=True)
