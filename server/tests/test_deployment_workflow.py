# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Exercise deployment paths with a fake engine; never contact a live stack."""
import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts.deployment import docker_operations as swarm
from scripts.deployment.deploy_workflow import DeploymentWorkflow
from scripts.deployment.requests import DeploymentRequest
from scripts.deployment.workflow import Outcome, Step, WorkflowError, run, when
from tests.test_swarm_deploy import configuration


class RunnerTests(unittest.TestCase):
    def test_skip_defer_and_cancel_stop_without_running_later_steps(self):
        """
        GIVEN the deployment workflow case configured with calls.
        WHEN run() runs.
        THEN calls equals ['observe'] and result.outcome equals Outcome.CANCELLED.
        """
        calls = []
        result = run([
            Step('skip', lambda: calls.append('skip'), lambda: when(False)),
            Step('unknown', lambda: calls.append('unknown'), lambda: when(None)),
            Step('observe', lambda: calls.append('observe')),
            Step('cancel', lambda: Outcome.CANCELLED),
            Step('never', lambda: calls.append('never')),
        ], preview=True)
        self.assertEqual(calls, ['observe'])
        self.assertEqual(result.outcome, Outcome.CANCELLED)
        self.assertEqual(result.steps[0][1], Outcome.SKIPPED)
        self.assertEqual(result.steps[1][1], Outcome.DEFERRED)

    def test_missing_observations_cannot_silently_skip_real_execution(self):
        """
        GIVEN the deployment workflow case configured with action.
        WHEN run() runs.
        THEN missing observations cannot silently skip real execution.
        """
        action = Mock()
        with self.assertRaisesRegex(WorkflowError, 'Required observations are unavailable'):
            run([Step('services', action, lambda: when(None))])
        action.assert_not_called()

    def test_preview_never_applies_mutations(self):
        """
        GIVEN the deployment workflow case configured with change.
        WHEN run() runs.
        THEN preview never applies mutations.
        """
        change = Mock()
        result = run([Step('change', change, mutates=True)], preview=True)
        change.assert_not_called()
        self.assertEqual(result.steps, (('change', Outcome.DEFERRED),))

    def test_failure_has_step_and_remedy_but_not_invalid_json_content(self):
        """
        GIVEN the deployment workflow fixtures used by this case.
        WHEN run() runs.
        THEN failure has step and remedy but not invalid JSON content.
        """
        def broken():
            raise json.JSONDecodeError('secret token value', 'secret token value', 0)
        with self.assertRaises(WorkflowError) as error:
            run([Step('read token', broken, remedy='Export a new pairing token.')])
        self.assertIn('read token', str(error.exception))
        self.assertIn('Export a new pairing token.', str(error.exception))
        self.assertNotIn('secret token value', str(error.exception))


class DeploymentPaths(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'deployment.json'
        self.saved = Path(self.temp.name) / 'state.json'
        self.path.write_text('{}')
        self.saved.write_text('{}')
        self.config = configuration()
        cache_patch = patch('shared.docling_models.ROOT', Path(self.temp.name) / 'models')
        cache_patch.start()
        self.addCleanup(cache_patch.stop)
        self.config['native_agent'] = False
        self.config['observability'] = False
        self.config.pop('native_pairing', None)
        self.events = []
        self.engine = Mock()
        self.engine.inspect.return_value = None
        self.config['settings']['DOCLING_AUDIO_ENABLED'] = 'false'
        def docker(*args, **kwargs):
            self.events.append(('docker', args))
            if args[0] == 'info':
                return json.dumps({'LocalNodeState': 'active', 'ControlAvailable': True, 'NodeID': 'manager'})
            if args[:2] == ('node', 'ls'):
                return 'manager'
            return ''
        self.engine.run.side_effect = docker
        self.ops = SimpleNamespace(**vars(swarm))
        self.ops.Docker = Mock(return_value=self.engine)
        self.config['tde'] = {'installation_id': '05231597-cd81-4aae-b0cb-97e19fe7207b'}
        self.ops.load_configuration = Mock(side_effect=lambda *a, **kw: copy.deepcopy(self.config))
        self.ops.saved_chat_identity = Mock(return_value='native_single_user')
        self.ops.choose_chat_identity = Mock(return_value='native_single_user')
        self.ops.validate_config = Mock()
        self.ops.state_path = Mock(return_value=self.saved)
        self.ops.confirm_continue = Mock(return_value=True)
        self.ops.unchanged = Mock(return_value=False)
        self.ops.live_service_drift = Mock(return_value=[])
        self.stack = {'services': {n: {'image': 'fake'} for n in ('postgres', 'one-time-db-migrate', 'console')}, 'secrets': {}}
        self.ops.render = Mock(side_effect=lambda config: (copy.deepcopy(self.stack), {}, {}))
        for name in ('write_json', 'save_state', 'refresh_native_trust', 'provision_secrets', 'verify_secrets',
                     'build_images', 'provision_resources', 'remove_replaced_services', 'deploy_subset',
                     'run_job', 'wait_services', 'verify_native', 'verify_keycloak_audit', 'cleanup_replaced_containers'):
            setattr(self.ops, name, Mock(side_effect=lambda *a, _name=name, **kw: self.events.append((_name, a))))
        for target, effect in (
            ('scripts.setup.administrator.ensure_administrator', lambda *args, **kwargs: None),
            ('scripts.deployment.identity_maintenance.initialize', lambda *args: None),
            ('scripts.deployment.identity_maintenance.install_timer', lambda *args: None),
            ('scripts.deployment.ingress_service.install', lambda *args: None),
            ('scripts.deployment.backup_service.install', lambda *args: None),
            ('scripts.deployment.export_service.install', lambda *args: None),
            ('scripts.deployment.export_manager.Manager', lambda *args: SimpleNamespace(provision_storage=lambda: True)),
            ('scripts.deployment.tde.install_mount', lambda *args: self.events.append(('tde_mount', args))),
            ('scripts.deployment.tde.provision', lambda *args: self.events.append(('tde_provision', args))),
            ('scripts.deployment.tde.install_loader', lambda *args: None),
            ('scripts.deployment.tde.verify_database', lambda *args: self.events.append(('verify_tde', args))),
            ('scripts.deployment.swarm_credentials.initialize', lambda *args: None),
            ('shared.docling_models.prepare', lambda *args, **kwargs: None),
            ('deployment.swarm.native_credentials.prepare', lambda docker, config: {}),
            ('deployment.swarm.gpu.deployment_settings', lambda docker, settings: settings),
        ):
            p = patch(target, side_effect=effect)
            p.start()
            self.addCleanup(p.stop)

    def execute(self, operation='update', **kwargs):
        flow = DeploymentWorkflow(DeploymentRequest(operation, self.path, yes=True, **kwargs), self.ops)
        with contextlib.redirect_stdout(io.StringIO()):
            from scripts.deployment.workflow import run
            result = run(flow.steps(), preview=operation == 'plan').exit_code
        return result

    def test_audio_choice_survives_setup_reruns(self):
        """GIVEN an existing install with audio disabled
        WHEN the operator enables audio, accepts that default, then disables it
        THEN each run uses and persists the chosen value for the next deployment.
        """
        self.path.write_text(json.dumps(self.config))
        self.ops.write_json = swarm.write_json
        for answers, expected in [(['typo', 'yes'], 'true'), ([''], 'true'), (['n'], 'false'), ([''], 'false')]:
            with self.subTest(answers=answers):
                flow = DeploymentWorkflow(DeploymentRequest('setup', self.path), self.ops)
                flow.choices.config = json.loads(self.path.read_text())
                flow.docker = self.engine
                with patch('builtins.input', side_effect=answers), \
                     patch('deployment.swarm.gpu.configure', side_effect=lambda _, settings: settings), \
                     patch('deployment.swarm.concurrency.configure', side_effect=lambda settings: settings):
                    flow.processing_choices()
                self.assertEqual(flow.choices.config['settings']['DOCLING_AUDIO_ENABLED'], expected)
                self.assertEqual(json.loads(self.path.read_text())['settings']['DOCLING_AUDIO_ENABLED'], expected)

    def test_all_running_compose_services_are_conflicts(self):
        """
        GIVEN the deployment workflow case configured with original and services.
        WHEN self.execute() runs.
        THEN all running compose services are conflicts.
        """
        original = self.engine.run.side_effect
        services = ['old-infrastructure']
        def docker(*args, **kwargs):
            if args[0] == 'ps':
                return 'infrastructure'
            if args[0] == 'inspect':
                return json.dumps([{'Config': {'Labels': {'com.docker.compose.service': service}}}
                                   for service in services])
            return original(*args, **kwargs)
        self.engine.run.side_effect = docker
        with self.assertRaisesRegex(WorkflowError, 'Conflicting non-Swarm'):
            self.execute()

    def test_setup_update_repair_follow_dependencies_and_verify_before_record(self):
        """
        GIVEN the deployment workflow fixtures used by this case.
        WHEN self.execute() runs.
        THEN self.execute() equals 0 and names.index() is less than names.index().
        """
        for operation in ('setup', 'update', 'repair'):
            with self.subTest(operation=operation):
                self.events.clear()
                self.assertEqual(self.execute(operation), 0)
                names = [name for name, _ in self.events]
                self.assertLess(names.index('build_images'), names.index('provision_resources'))
                self.assertLess(names.index('run_job'), names.index('verify_native'))
                self.assertLess(names.index('tde_provision'), names.index('verify_tde'))
                self.assertNotIn('tde_initialize', names)
                self.assertLess(names.index('verify_tde'), names.index('run_job'))
                self.assertLess(names.index('verify_native'), names.index('cleanup_replaced_containers'))
                groups = [args[3] for name, args in self.events if name == 'deploy_subset']
                self.assertEqual(groups[0], ['postgres'])
                self.assertLess(groups.index(['rabbitmq', 'keycloak', 'fastembed', 'docling', 'docling-model-worker']), groups.index(['bifrost', 'oauth2-proxy', 'signoz-authz']))

    def test_unchanged_deployment_still_verifies_without_restarting_services(self):
        """
        GIVEN the deployment workflow fixtures used by this case.
        WHEN self.execute() runs.
        THEN self.execute() equals 0 and self.ops.deploy_subset receives no calls.
        """
        self.ops.unchanged.return_value = True
        self.assertEqual(self.execute(), 0)
        self.ops.deploy_subset.assert_not_called()
        self.ops.wait_services.assert_called_once()
        self.ops.verify_native.assert_called_once()
        self.ops.verify_keycloak_audit.assert_called_once()
        self.ops.cleanup_replaced_containers.assert_called_once()

    def test_live_drift_restores_services_even_when_saved_definition_matches(self):
        """
        GIVEN the deployment workflow scenario where saved definition matches.
        WHEN self.execute() runs.
        THEN live drift restores services even when saved definition matches.
        """
        self.ops.unchanged.return_value = True
        self.ops.live_service_drift.return_value = ['console']
        self.assertEqual(self.execute(), 0)
        self.ops.deploy_subset.assert_called()

    def test_declining_preparation_never_creates_engine_or_writes_settings(self):
        """
        GIVEN the deployment workflow fixtures used by this case.
        WHEN self.execute() runs.
        THEN declining preparation never creates engine or writes settings.
        """
        self.ops.confirm_continue.return_value = False
        self.assertEqual(self.execute(), 0)
        self.ops.Docker.assert_not_called()
        self.ops.write_json.assert_not_called()
        self.ops.build_images.assert_not_called()

    def test_declining_cutover_keeps_prepared_resources_and_running_services(self):
        """
        GIVEN the deployment workflow fixtures used by this case.
        WHEN self.execute() runs.
        THEN declining cutover keeps prepared resources and running services.
        """
        self.ops.confirm_continue.side_effect = [True, True, False]
        self.assertEqual(self.execute(), 0)
        self.ops.build_images.assert_called_once()
        self.ops.provision_resources.assert_called_once()
        self.ops.deploy_subset.assert_not_called()
        self.ops.cleanup_replaced_containers.assert_not_called()

    def test_preview_never_probes_or_mutates_engine_and_only_writes_preview(self):
        """
        GIVEN the deployment workflow fixtures used by this case.
        WHEN self.execute() runs.
        THEN preview never probes or mutates engine and only writes preview.
        """
        self.assertEqual(self.execute('plan'), 0)
        self.engine.run.assert_not_called()
        self.ops.build_images.assert_not_called()
        self.ops.refresh_native_trust.assert_not_called()
        self.ops.save_state.assert_not_called()
        self.ops.provision_resources.assert_not_called()
        self.ops.write_json.assert_called_once()
        self.assertEqual(self.ops.write_json.call_args.args[0].name, 'state.preview.json')

    def test_failed_job_stops_consumers_and_rerun_rechecks_engine(self):
        """
        GIVEN the deployment workflow fixtures used by this case.
        WHEN self.execute() runs.
        THEN failed job stops consumers and rerun rechecks engine.
        """
        self.ops.run_job.side_effect = swarm.DeploymentError('migration failed')
        with self.assertRaisesRegex(WorkflowError, 'database: migration failed'):
            self.execute()
        self.ops.verify_native.assert_not_called()
        self.assertEqual(self.ops.deploy_subset.call_count, 1)
        self.ops.run_job.side_effect = None
        self.assertEqual(self.execute(), 0)
        probes = [a for name, a in self.events if name == 'docker' and a[0] == 'info']
        self.assertEqual(len(probes), 2)

    def test_monitoring_is_optional_and_schema_precedes_signoz(self):
        """
        GIVEN the deployment workflow fixtures used by this case.
        WHEN self.execute() runs.
        THEN monitoring is optional and schema precedes signoz.
        """
        self.config['observability'] = True
        self.assertEqual(self.execute(), 0)
        jobs = [args[3] for name, args in self.events if name == 'run_job']
        self.assertEqual(jobs, ['one-time-db-migrate', 'one-time-clickhouse-user-scripts', 'one-time-signoz-schema-migrator'])

    def test_failed_verification_never_records_success_or_cleans_up(self):
        """
        GIVEN the deployment workflow fixtures used by this case.
        WHEN self.execute() runs.
        THEN failed verification never records success or cleans up.
        """
        self.ops.verify_native.side_effect = swarm.DeploymentError('Native unavailable')
        with self.assertRaisesRegex(WorkflowError, 'verification: Native unavailable'):
            self.execute()
        self.assertNotIn('stack.deployed.json', [call.args[0].name for call in self.ops.write_json.call_args_list])
        self.ops.cleanup_replaced_containers.assert_not_called()

    def test_gpu_execution_checks_precede_resource_preparation(self):
        """
        GIVEN the deployment workflow fixtures used by this case.
        WHEN self.execute() runs.
        THEN self.execute() equals 0 and len() equals 2.
        """
        self.config['settings']['FASTEMBED_GPU_UUID'] = 'gpu-embedding'
        self.config['settings']['DOCLING_GPU_UUID'] = 'gpu-parsing'
        self.stack['services'].update(fastembed={'image': 'embedding'}, docling={'image': 'parsing'})
        self.assertEqual(self.execute(), 0)
        checks = [(i, args) for i, (name, args) in enumerate(self.events)
                  if name == 'docker' and args[:2] == ('run', '--rm')]
        resources = next(i for i, (name, _) in enumerate(self.events) if name == 'provision_resources')
        self.assertEqual(len(checks), 2)
        self.assertTrue(all(i < resources for i, _ in checks))
        self.assertIn('NVIDIA_VISIBLE_DEVICES=gpu-embedding', checks[0][1])
        self.assertIn('NVIDIA_VISIBLE_DEVICES=gpu-parsing', checks[1][1])


if __name__ == '__main__':
    unittest.main()
