"""Test Swarm rendering and deployment workflows with temporary settings and fake Docker."""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import deploy as command_line
from scripts.deployment import docker_operations as swarm


def configuration():
    settings = {}
    for key, op, default in swarm.VARIABLE.findall(swarm.TEMPLATE.read_text()):
        if key in swarm.SECRET_KEYS: continue
        if key.endswith('PORT'): settings[key] = '18080'
        elif op == ':?': settings[key] = 'http://localhost:18080' if 'URL' in key else 'test'
    settings.update(APP_ENV='development', STACK_NAME='test', MCP_IDENTITY_MODE='native_single_user')
    return dict(version=1,stack='test',docker_context='test',observability=False,
                native_agent=False,insecure_local_development=True,settings=settings,
                secrets={},images={},completed_jobs={},native_pairing={
                    'protocol_version':3, 'state':'paired', 'identity':{
                        'endpoint':'https://windows.test:7446','server_name':'native-test.rokorag.invalid',
                        'root':'public-root', 'controller_id':'test'},
                    'credential':{'key':'application_key','certificate':'application_certificate'}})


class SwarmTests(unittest.TestCase):
    def setUp(self):
        from scripts.deployment.deploy_workflow import DeploymentWorkflow
        from scripts.deployment.workflow import run
        patcher = patch.object(DeploymentWorkflow, 'run', lambda flow: run(flow.steps(), preview=flow.request.operation == 'plan').exit_code)
        patcher.start()
        self.addCleanup(patcher.stop)
        model_patch = patch('shared.docling_models.prepare')
        model_patch.start()
        self.addCleanup(model_patch.stop)

    def test_diagnostic_identity_is_configured_before_chat(self):
        """GIVEN a Personal installation WHEN rendered without chat THEN search receives its explicit identity mode."""
        config = configuration()
        config['settings']['MCP_ENABLED'] = 'false'
        stack, _, _ = swarm.render(config)
        env = stack['services']['rokorag']['environment']
        self.assertEqual(env['MCP_ENABLED'], 'false')
        self.assertEqual(env['MCP_IDENTITY_MODE'], 'native_single_user')

    def test_upgrade_reuses_original_gateway_secret_and_canonical_service(self):
        """GIVEN legacy settings and saved Docker secret metadata.
        WHEN the installer loads and renders the upgraded stack.
        THEN it uses the BiFrost service and preserves the credential reference.
        """
        settings = json.loads((swarm.ROOT / 'deployment/swarm/development.json').read_text(encoding='utf-8'))
        settings['native_agent'] = False
        settings['settings']['NATIVE_AGENT_CLIENT_MODE'] = 'logging'
        settings['settings']['MCP_ENABLED'] = 'false'
        old_reference = {'name': settings['stack'] + '_litellm_master_key_v1', 'fingerprint': 'saved'}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'settings.json'
            settings['settings']['LITELLM_HOST_PORT'] = settings['settings'].pop('BIFROST_HOST_PORT')
            settings['settings']['LITELLM_PUBLIC_URL'] = settings['settings'].pop('BIFROST_PUBLIC_URL')
            path.write_text(json.dumps(settings))
            state_path = path.with_name('legacy-state.json')
            swarm.save_state(state_path, {**settings, 'secrets': {'LITELLM_MASTER_KEY': old_reference}})
            with patch.object(swarm, 'state_path', return_value=state_path):
                upgraded = swarm.load_configuration(path)
        stack, _, _ = swarm.render(upgraded)
        self.assertNotIn('litellm', stack['services'])
        self.assertIn('bifrost', stack['services'])
        self.assertIn('litellm', stack['services']['bifrost']['networks']['rokorag']['aliases'])
        self.assertEqual(stack['services']['rokorag']['environment']['BIFROST_URL'], 'http://bifrost:4000')
        self.assertEqual(stack['secrets']['BIFROST_MASTER_KEY']['name'], old_reference['name'])
        self.assertEqual(upgraded['secrets']['BIFROST_MASTER_KEY'], old_reference)

    def test_search_traces_enabled_by_default_and_can_be_disabled(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN the expected value equals expected.
        """
        config = configuration()
        config['native_agent'] = True
        config['settings'].update(MCP_ENABLED='true', MCP_CLAUDE_ENABLED='true')
        for expected in ('true', 'false'):
            if expected == 'false':
                config['settings']['ROKORAG_SEARCH_TRACE'] = 'false'
            stack, _, _ = swarm.render(config)
            for service in ('rokorag', 'mcp', 'mcp-claude'):
                self.assertEqual(stack['services'][service]['environment']['ROKORAG_SEARCH_TRACE'], expected)

    def test_native_chat_removes_development_identity_and_folder(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN native chat removes development identity and folder.
        """
        config = configuration()
        config['native_agent'] = True
        config['settings'].update(MCP_ENABLED='true', MCP_AUTH_MODE='native_single_user', ROKORAG_CHAT_ISSUER='https://auth.example.test')
        stack, _, _ = swarm.render(config)
        env = stack['services']['mcp']['environment']
        self.assertNotIn('ROKORAG_MCP_DEV_MODE', env)
        self.assertNotIn('ROKORAG_SEARCH_SUBJECT_SID', env)
        self.assertEqual(env['MCP_AUTH_MODE'], 'native_single_user')

    def test_tunnel_manager_uses_private_application_gateway(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.TEMPLATE.read_text() runs.
        THEN tunnel manager uses private application gateway.
        """
        template = json.loads(swarm.TEMPLATE.read_text())
        manager = template['services']['mcp-tunnel-manager']
        gateway = template['services']['native-gateway']
        self.assertNotIn('ports', manager)
        self.assertNotIn('ports', gateway)
        self.assertEqual(gateway['networks'], ['native-access'])
        self.assertEqual(gateway['entrypoint'], ['/usr/local/bin/envoy'])
        self.assertEqual(gateway['user'], '0:0')
        self.assertEqual(manager['environment']['NATIVE_AGENT_GRPC_ADDRESS'], 'native-gateway:7445')
        self.assertIn('native-access', manager['networks'])
        self.assertNotIn('native-access', template['services']['docling']['networks'])
        self.assertNotIn('native-access', template['services']['fastembed']['networks'])

    def test_provider_keys_are_runtime_only_and_bifrost_builds_adapter(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN provider keys are runtime only and BiFrost builds adapter.
        """
        config = configuration()
        stack, builds, _ = swarm.render(config)
        self.assertEqual(builds['bifrost']['dockerfile'], 'deployment/Dockerfile.bifrost')
        self.assertNotIn('OPENAI_API_KEY', swarm.SECRET_KEYS)
        self.assertNotIn('OPENAI_API_KEY', stack['services']['bifrost']['environment'])
        config['settings']['OPENAI_API_KEY'] = 'fixture-not-a-real-key'
        with self.assertRaisesRegex(swarm.DeploymentError, 'must not contain credentials'):
            swarm.validate_config(config)

    def test_mcp_is_optional_and_disabled_for_existing_settings(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN MCP is optional and disabled for existing settings.
        """
        stack, builds, _ = swarm.render(configuration())
        self.assertNotIn('mcp', stack['services'])
        self.assertNotIn('mcp', builds)
        self.assertEqual(stack['services']['rokorag']['environment']['MCP_AUTH_MODE'], 'disabled')
        self.assertNotIn('NATIVE_AGENT_AUTHZ_ADDRESS', stack['services']['rokorag']['environment'])
        self.assertNotIn('query_agent_socket', str(stack['services']['rokorag'].get('volumes', [])))

    def test_mcp_internal_service_and_backend_require_authorization(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN builds['mcp']['dockerfile'] equals 'deployment/Dockerfile.mcp' and 'ports'
          is absent from mcp.
        """
        config = configuration()
        config['native_agent'] = True
        config['settings'].update(MCP_ENABLED='true', MCP_AUTH_MODE='native_single_user', ROKORAG_CHAT_ISSUER='https://auth.example.test')
        stack, builds, assets = swarm.render(config)
        mcp = stack['services']['mcp']
        self.assertEqual(builds['mcp']['dockerfile'], 'deployment/Dockerfile.mcp')
        self.assertNotIn('ports', mcp)
        self.assertNotIn('secrets', mcp)
        self.assertEqual(mcp['networks'], ['rokorag'])
        self.assertEqual(mcp['environment']['ROKORAG_SEARCH_URL'], 'http://rokorag:8000')
        self.assertNotIn('ROKORAG_SEARCH_SUBJECT_SID', mcp['environment'])
        self.assertEqual(mcp['environment']['ROKORAG_MCP_ALLOWED_HOSTS'], 'mcp:8025,test_mcp:8025')
        self.assertEqual(mcp['healthcheck']['test'][-1], '--health')
        backend = stack['services']['rokorag']['environment']
        self.assertNotIn('ROKORAG_SEARCH_TEST_FOLDER_ID', backend)
        self.assertEqual(backend['MCP_AUTH_MODE'], 'native_single_user')
        self.assertNotIn('ROKORAG_SEARCH_SUBJECT_SID', backend)
        self.assertEqual(backend['NATIVE_AGENT_AUTHZ_ADDRESS'], 'native-gateway:7445')
        gateway = stack['services']['native-gateway']
        self.assertEqual(len(gateway['secrets']), 2)
        gateway_config = assets[gateway['configs'][0]['source']]
        self.assertIn(b'/rokorag.native.v1.FileAuthorization/AuthorizeChatBatch', gateway_config)
        self.assertIn(b'/rokorag.native.v1.StorageData/', gateway_config)
        for name, service in stack['services'].items():
            if name != 'native-gateway':
                self.assertFalse(any(m['source'].startswith('native_') for m in service.get('secrets', [])))
        config['settings']['MCP_ENABLED'] = 'false'
        disabled, _, _ = swarm.render(config)
        self.assertNotIn('mcp', disabled['services'])
        self.assertNotIn('native-agent-query-proxy', disabled['services'])
        self.assertNotIn('ROKORAG_SEARCH_TEST_FOLDER_ID', disabled['services']['rokorag']['environment'])

    def test_mcp_requires_supported_authorization(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN MCP requires supported authorization.
        """
        config = configuration()
        config['settings']['MCP_ENABLED'] = 'true'
        with self.assertRaisesRegex(swarm.DeploymentError, 'Native Agent'):
            swarm.render(config)
        config['settings']['ROKORAG_CHAT_ISSUER'] = 'https://auth.example.test'
        with self.assertRaisesRegex(swarm.DeploymentError, 'Native Agent'):
            swarm.render(config)
        for mode in ['development', 'none', 'local_ad', 'entra']:
            config['settings']['MCP_AUTH_MODE'] = mode
            with self.assertRaises(swarm.DeploymentError):
                swarm.render(config)

    def test_removed_mcp_requires_deployment_even_when_remaining_services_match(self):
        """
        GIVEN the swarm deploy scenario where remaining services match.
        WHEN swarm.render() runs.
        THEN removed MCP requires deployment even when remaining services match.
        """
        stack, _, _ = swarm.render(configuration())
        config = configuration()
        config['service_fingerprints'] = {n: swarm.digest(json.dumps(s, sort_keys=True))
                                        for n, s in stack['services'].items() if n not in swarm.JOBS}
        config['completed_jobs'] = {n: swarm.digest(json.dumps(s, sort_keys=True))
                                    for n, s in stack['services'].items() if n in swarm.JOBS}
        self.assertTrue(swarm.unchanged(config, stack))
        config['service_fingerprints']['mcp'] = 'previous'
        self.assertFalse(swarm.unchanged(config, stack))

    def test_fastembed_choice_changes_image_inputs_and_device(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN cpu_builds['fastembed']['args']['FASTEMBED_EXTRA'] equals
          'fastembed-service' and gpu_builds['fastembed']['args']['FASTEMBED_EXTRA']
          equals 'fastembed-gpu-service'.
        """
        config = configuration()
        cpu, cpu_builds, _ = swarm.render(config)
        config['settings']['FASTEMBED_GPU_UUID'] = 'GPU-ae286284-0c32-18a6-b461-92b71d87ed68'
        gpu, gpu_builds, _ = swarm.render(config)
        self.assertEqual(cpu_builds['fastembed']['args']['FASTEMBED_EXTRA'], 'fastembed-service')
        self.assertEqual(gpu_builds['fastembed']['args']['FASTEMBED_EXTRA'], 'fastembed-gpu-service')
        self.assertNotEqual(swarm.source_fingerprint(cpu_builds['fastembed']), swarm.source_fingerprint(gpu_builds['fastembed']))
        self.assertEqual(cpu['services']['fastembed']['environment']['FASTEMBED_DEVICE'], 'cpu')
        env = gpu['services']['fastembed']['environment']
        self.assertEqual(env['FASTEMBED_DEVICE'], 'cuda')
        self.assertEqual(env['CUDA_VISIBLE_DEVICES'], config['settings']['FASTEMBED_GPU_UUID'])
    def test_docling_gpu_selection_and_cpu_reset(self):
        """
        GIVEN the swarm deploy case configured with device.
        WHEN swarm.render() runs.
        THEN env['DOCLING_DEVICE'] equals 'cuda:0' and env['CUDA_VISIBLE_DEVICES']
          equals device.
        """
        config = configuration()
        device = 'GPU-ae286284-0c32-18a6-b461-92b71d87ed68'
        config['settings']['DOCLING_GPU_UUID'] = device
        stack, _, _ = swarm.render(config)
        env = stack['services']['docling']['environment']
        self.assertEqual(env['DOCLING_DEVICE'], 'cuda:0')
        self.assertEqual(env['CUDA_VISIBLE_DEVICES'], device)
        self.assertEqual(env['NVIDIA_VISIBLE_DEVICES'], device)
        console_env = stack['services']['console']['environment']
        self.assertEqual(console_env['ROKORAG_PARSING_GPU_UUID'], device)
        self.assertEqual(int(console_env['ROKORAG_PARSING_REPLICAS']) *
                         int(console_env['ROKORAG_PARSING_WORKERS']),
                         stack['services']['docling']['deploy']['replicas'] *
                         int(env['DOCLING_SERVE_ENG_LOC_NUM_WORKERS']))
        config['settings']['DOCLING_GPU_UUID'] = ''
        stack, _, _ = swarm.render(config)
        env = stack['services']['docling']['environment']
        self.assertEqual(env['DOCLING_DEVICE'], 'cpu')
        self.assertEqual(env['CUDA_VISIBLE_DEVICES'], '')
        self.assertEqual(env['NVIDIA_VISIBLE_DEVICES'], 'void')
        self.assertEqual(stack['services']['console']['environment']['ROKORAG_PARSING_GPU_UUID'], '')
    def test_global_exclusions_are_a_shared_versioned_config(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN global exclusions are a shared versioned config.
        """
        config = configuration()
        config['settings']['INDEXING_EXCLUDE_PATTERNS'] = '["~$*", "*.tmp"]'
        stack, _, assets = swarm.render(config)
        sources = []
        for name in ('rokorag', 'indexing-worker', 'scan-worker'):
            service = stack['services'][name]
            self.assertEqual(service['environment']['ROKORAG_INDEXING_CONFIG'], '/run/configs/indexing.json')
            sources.append(next(m['source'] for m in service['configs'] if m['target'] == '/run/configs/indexing.json'))
        self.assertEqual(len(set(sources)), 1)
        self.assertEqual(json.loads(assets[sources[0]])['exclude_patterns'], ['~$*', '*.tmp'])
        config['settings']['INDEXING_EXCLUDE_PATTERNS'] = '[]'
        _, _, changed = swarm.render(config)
        self.assertNotIn(sources[0], changed)
        for invalid in ('{}', '[1]', '[""]', 'not json'):
            config['settings']['INDEXING_EXCLUDE_PATTERNS'] = invalid
            with self.assertRaisesRegex(swarm.DeploymentError, 'INDEXING_EXCLUDE_PATTERNS'):
                swarm.render(config)

    def test_rabbitmq_replaces_engine_services_and_uses_fixed_runner_slots(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN RabbitMQ replaces engine services and uses fixed runner slots.
        """
        stack, _, _ = swarm.render(configuration())
        services = stack['services']
        self.assertIn('rabbitmq', services)
        self.assertIn('scan-worker', services)
        self.assertEqual(services['indexing-worker']['deploy']['replicas'], 4)
        self.assertEqual(services['indexing-worker']['environment']['PIPELINE_SLOT'], '{{.Task.Slot}}')
        self.assertNotIn('temporal', json.dumps(stack).lower())
        self.assertEqual({n for n in services if n.endswith('-worker')}, {'scan-worker', 'indexing-worker', 'docling-model-worker'})

    def test_removed_services_are_stopped_before_new_consumers(self):
        """
        GIVEN the swarm deploy case configured with docker.
        WHEN unittest.mock.call() runs.
        THEN removed services are stopped before new consumers.
        """
        docker = Mock()
        docker.run.side_effect = ['test_old-worker\ntest_rabbitmq\nother_old-worker', '', '']
        swarm.remove_replaced_services(docker, {'stack': 'test'}, {'services': {'rabbitmq': {}}})
        self.assertIn(unittest.mock.call('service', 'rm', 'test_old-worker'), docker.run.call_args_list)

    def test_schema_change_quiesces_console_and_indexing_before_removal(self):
        """GIVEN an existing stack running under the legacy gateway name.
        WHEN the upgraded stack changes the migration and gateway service name.
        THEN the installer quiesces database consumers and removes the old gateway.
        """
        docker = Mock()
        def run(*args, **kwargs):
            if args[:2] == ('service','ls'):
                return 'test_console\ntest_indexing-worker\ntest_postgres\ntest_litellm'
            return ''
        docker.run.side_effect = run
        swarm.remove_replaced_services(docker, {'stack':'test'}, {'services':{
            'console':{}, 'indexing-worker':{}, 'postgres':{}, 'bifrost':{},
            'one-time-db-migrate':{'image':'new'}}})
        calls = docker.run.call_args_list
        scale = unittest.mock.call('service','scale','test_console=0','test_indexing-worker=0','test_litellm=0')
        remove = unittest.mock.call('service','rm','test_console','test_indexing-worker','test_litellm')
        self.assertLess(calls.index(scale), calls.index(remove))


    def test_secret_loader_rejects_entrypoint_override(self):
        """
        GIVEN the swarm deploy case configured with template.
        WHEN swarm.render() runs.
        THEN secret loader rejects entrypoint override.
        """
        template = json.loads(swarm.TEMPLATE.read_text())
        template['services']['rabbitmq']['entrypoint'] = ['/bin/sh']
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'stack.json'
            path.write_text(json.dumps(template))
            with patch.object(swarm, 'TEMPLATE', path):
                with self.assertRaisesRegex(swarm.DeploymentError, 'rabbitmq: entrypoint override'):
                    swarm.render(configuration())


    def test_native_probe_reports_service_phase_and_safe_status(self):
        """
        GIVEN the swarm deploy case configured with docker.
        WHEN swarm.verify_native() runs.
        THEN native probe reports service phase and safe status.
        """
        docker = Mock()
        docker.run.side_effect = ['container'] + [json.dumps({'phase':'health','status':'UNAVAILABLE'})] * 3
        with patch.object(swarm.time, 'sleep'), self.assertRaisesRegex(swarm.DeploymentError, 'console: Native Agent health verification failed \\(UNAVAILABLE\\)'):
            swarm.verify_native(docker, {'native_agent':True,'stack':'test'})
        self.assertEqual(docker.run.call_count, 4)

    def test_native_probe_retries_transient_failure_then_checks_both_consumers(self):
        """
        GIVEN the swarm deploy case configured with docker and good.
        WHEN swarm.verify_native() runs.
        THEN native probe retries transient failure then checks both consumers.
        """
        docker = Mock()
        good = json.dumps({'phase':'complete','status':'OK'})
        docker.run.side_effect = ['console', json.dumps({'phase':'health','status':'UNAVAILABLE'}), good, 'application', good, 'indexer', good, 'scanner', good]
        with patch.object(swarm.time, 'sleep') as sleep:
            swarm.verify_native(docker, {'native_agent':True,'stack':'test'})
        sleep.assert_called_once_with(2)
        self.assertEqual(docker.run.call_count, 9)

    def test_native_probe_does_not_retry_authentication_failure(self):
        """
        GIVEN the swarm deploy case configured with docker.
        WHEN swarm.verify_native() runs.
        THEN native probe does not retry authentication failure.
        """
        docker = Mock()
        docker.run.side_effect = ['console', json.dumps({'phase':'health','status':'UNAUTHENTICATED'})]
        with patch.object(swarm.time, 'sleep') as sleep, self.assertRaisesRegex(swarm.DeploymentError, 'UNAUTHENTICATED'):
            swarm.verify_native(docker, {'native_agent':True,'stack':'test'})
        sleep.assert_not_called()
        self.assertEqual(docker.run.call_count, 2)

    def test_native_probe_does_not_echo_unexpected_output(self):
        """
        GIVEN the swarm deploy case configured with docker.
        WHEN swarm.verify_native() runs.
        THEN native probe does not echo unexpected output.
        """
        docker = Mock()
        docker.run.side_effect = ['container', json.dumps({'phase':'health','status':'private-value'})]
        with self.assertRaises(swarm.DeploymentError) as caught:
            swarm.verify_native(docker, {'native_agent':True,'stack':'test'})
        self.assertNotIn('private-value', str(caught.exception))

    def test_native_probe_checks_all_consumer_services(self):
        """
        GIVEN the swarm deploy case configured with docker.
        WHEN swarm.verify_native() runs.
        THEN docker.run.call_count equals 8.
        """
        docker = Mock()
        docker.run.side_effect = ['console', json.dumps({'phase':'complete','status':'OK'}),
                                  'application', json.dumps({'phase':'complete','status':'OK'}),
                                  'indexer', json.dumps({'phase':'complete','status':'OK'}),
                                  'scanner', json.dumps({'phase':'complete','status':'OK'})]
        swarm.verify_native(docker, {'native_agent':True,'stack':'test'})
        self.assertEqual(docker.run.call_count, 8)

    def test_application_probe_executes_real_audit_client_without_control_client_mode(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN server.start() runs.
        THEN sleep receives no calls and len() equals 1.
        """
        import io
        import os
        import sys
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import redirect_stdout
        import grpc
        from rokorag.native.v1 import audit_pb2, audit_pb2_grpc

        for failure, expected in [(None, None), (grpc.StatusCode.PERMISSION_DENIED, 'AUDIT_ACCESS_DENIED'),
                                  (grpc.StatusCode.UNAVAILABLE, 'AUDIT_RECORDING_UNAVAILABLE'),
                                  ('wrong-uuid', 'AUDIT_PROTOCOL_ERROR')]:
            with self.subTest(failure=failure):
                received = []

                class Audit(audit_pb2_grpc.AuditServicer):
                    def Submit(self, request, context):
                        received.append(request)
                        if isinstance(failure, grpc.StatusCode):
                            context.abort(failure, 'Windows audit recording could not be confirmed.')
                        return audit_pb2.SubmitAuditResponse(
                            event_uuid='wrong' if failure == 'wrong-uuid' else request.event_uuid)

                server = grpc.server(ThreadPoolExecutor(max_workers=1))
                audit_pb2_grpc.add_AuditServicer_to_server(Audit(), server)
                port = server.add_insecure_port('127.0.0.1:0')
                server.start()
                good = json.dumps({'phase': 'complete', 'status': 'OK'})

                def run(*args):
                    if args[0] == 'ps':
                        return args[-1].split('test_')[-1]
                    if args[1] != 'rokorag':
                        return good
                    output = io.StringIO()
                    # Execute the exact generated program, using the real audit client
                    # and a local gRPC server. The application has no control-client mode.
                    with patch.dict(os.environ, {'NATIVE_AGENT_GRPC_ADDRESS': f'127.0.0.1:{port}'}, clear=True), \
                         patch.object(sys, 'argv', ['-c', args[5]]), redirect_stdout(output):
                        exec(compile(args[4], '<deployment-probe>', 'exec'), {})
                    return output.getvalue()

                try:
                    docker = Mock()
                    docker.run.side_effect = run
                    with patch.object(swarm.time, 'sleep') as sleep:
                        if expected:
                            with self.assertRaisesRegex(swarm.DeploymentError, expected):
                                swarm.verify_native(docker, {'native_agent': True, 'stack': 'test'})
                        else:
                            swarm.verify_native(docker, {'native_agent': True, 'stack': 'test'})
                        sleep.assert_not_called()
                    self.assertEqual(len(received), 1)
                    self.assertEqual(received[0].action, 'transport.probe')
                finally:
                    server.stop(0).wait()

    def test_native_probe_reports_disabled_control_client_as_configuration_error(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.verify_native() runs.
        THEN native probe reports disabled control client as configuration error.
        """
        import io
        import os
        import sys
        from contextlib import redirect_stdout

        for mode in ('disabled', 'logging'):
            with self.subTest(mode=mode):
                def run(*args):
                    if args[0] == 'ps':
                        return 'console'
                    output = io.StringIO()
                    with patch.dict(os.environ, {'NATIVE_AGENT_CLIENT_MODE': mode}, clear=True), \
                         patch.object(sys, 'argv', ['-c', args[5]]), redirect_stdout(output):
                        exec(compile(args[4], '<deployment-probe>', 'exec'), {})
                    return output.getvalue()

                docker = Mock()
                docker.run.side_effect = run
                with self.assertRaisesRegex(swarm.DeploymentError, 'configuration.*Native health was not checked'):
                    swarm.verify_native(docker, {'native_agent': True, 'stack': 'test'})

    def test_native_probe_checks_every_worker_replica(self):
        """
        GIVEN the swarm deploy case configured with good and docker.
        WHEN swarm.verify_native() runs.
        THEN checked equals the expected value.
        """
        good = json.dumps({'phase': 'complete', 'status': 'OK'})
        docker = Mock()
        docker.run.side_effect = ['console', good, 'application', good, 'worker1 worker2 worker3 worker4',
                                  good, good, good, good, 'scanner', good]
        swarm.verify_native(docker, {'native_agent': True, 'stack': 'test'})
        checked = [c.args[1] for c in docker.run.call_args_list if c.args[0] == 'exec']
        self.assertEqual(checked, ['console', 'application', 'worker1', 'worker2', 'worker3', 'worker4', 'scanner'])

    def test_native_probe_rejects_failure_in_later_replica(self):
        """
        GIVEN the swarm deploy case configured with good and bad.
        WHEN swarm.verify_native() runs.
        THEN native probe rejects failure in later replica.
        """
        good = json.dumps({'phase': 'complete', 'status': 'OK'})
        bad = json.dumps({'phase': 'health', 'status': 'UNAUTHENTICATED'})
        docker = Mock()
        docker.run.side_effect = ['console', good, 'application', good, 'worker1 worker2', good, bad]
        with self.assertRaisesRegex(swarm.DeploymentError, 'indexing-worker:.*UNAUTHENTICATED'):
            swarm.verify_native(docker, {'native_agent': True, 'stack': 'test'})

    def test_native_probe_rejects_missing_worker(self):
        """
        GIVEN the swarm deploy case configured with good and docker.
        WHEN swarm.verify_native() runs.
        THEN native probe rejects missing worker.
        """
        good = json.dumps({'phase': 'complete', 'status': 'OK'})
        docker = Mock()
        docker.run.side_effect = ['console', good, 'application', good, '']
        with self.assertRaisesRegex(swarm.DeploymentError, 'indexing-worker: no running task'):
            swarm.verify_native(docker, {'native_agent': True, 'stack': 'test'})


    def test_confirmation_requires_explicit_yes_and_handles_eof(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.confirm_continue() runs.
        THEN confirmation requires explicit yes and handles eof.
        """
        for answer, expected in [('Y',True),('y',True),('N',False),('n',False)]:
            with self.subTest(answer=answer), patch('builtins.input',return_value=answer):
                self.assertEqual(swarm.confirm_continue(),expected)
        with patch('builtins.input', side_effect=['', ' ', 'yes', 'no', 'invalid', 'Y']) as prompt:
            self.assertTrue(swarm.confirm_continue())
            self.assertEqual(prompt.call_count, 6)
        with patch('builtins.input',side_effect=EOFError), self.assertRaisesRegex(swarm.DeploymentError,'--yes'):
            swarm.confirm_continue()
        with patch('builtins.input') as prompt:
            self.assertTrue(swarm.confirm_continue(True))
            prompt.assert_not_called()

    def test_chat_identity_defaults_to_saved_mode(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.choose_chat_identity() runs.
        THEN chat identity defaults to saved mode.
        """
        with patch('builtins.input', return_value='') as prompt:
            self.assertEqual(swarm.choose_chat_identity('entra', None), 'entra')
            prompt.assert_called_once()
            self.assertIn('Enter keeps current', prompt.call_args.args[0])
        with patch('builtins.input', return_value='2') as prompt:
            self.assertEqual(swarm.choose_chat_identity(None, None), 'entra')
            self.assertNotIn('Enter keeps current', prompt.call_args.args[0])
        with patch('builtins.input') as prompt:
            self.assertEqual(swarm.choose_chat_identity('entra', None, unattended=True), 'entra')
            prompt.assert_not_called()

    def test_chat_identity_downgrade_requires_explicit_confirmation(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.choose_chat_identity() runs.
        THEN chat identity downgrade requires explicit confirmation.
        """
        with patch('builtins.input', side_effect=['native_single_user', 'no']):
            with self.assertRaisesRegex(swarm.DeploymentError, 'not confirmed'):
                swarm.choose_chat_identity('entra', None)
        with patch('builtins.input', return_value='SINGLE USER'), patch('builtins.print') as output:
            self.assertEqual(swarm.choose_chat_identity('entra', 'native_single_user', unattended=True),
                             'native_single_user')
        self.assertIn('SECURITY CHANGE', ' '.join(str(call) for call in output.call_args_list))
        with patch('builtins.input', side_effect=EOFError):
            with self.assertRaisesRegex(swarm.DeploymentError, 'not confirmed'):
                swarm.choose_chat_identity('entra', 'native_single_user', unattended=True)

    def test_first_single_user_selection_explains_profile_without_change_warning(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.choose_chat_identity() runs.
        THEN swarm.choose_chat_identity() equals 'native_single_user' and 'Native Agent
          process user' appears in printed.
        """
        with patch('builtins.input', side_effect=['1', 'SINGLE USER']), patch('builtins.print') as output:
            self.assertEqual(swarm.choose_chat_identity(None, None), 'native_single_user')
        printed = ' '.join(str(call) for call in output.call_args_list)
        self.assertIn('Native Agent process user', printed)
        self.assertIn('identity of the SSO user will be ignored', printed)
        self.assertNotIn('SECURITY CHANGE', printed)

    def test_chat_identity_sso_instructions_and_unattended_migration(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.choose_chat_identity() runs.
        THEN swarm.choose_chat_identity() equals 'entra' and 'Configure chat identity'
          appears in ' '.join().
        """
        with patch('builtins.print') as output:
            self.assertEqual(swarm.choose_chat_identity('native_single_user', 'entra'), 'entra')
            self.assertIn('Configure chat identity', ' '.join(str(call) for call in output.call_args_list))
        with self.assertRaisesRegex(swarm.DeploymentError, '--chat-identity'):
            swarm.choose_chat_identity(None, None, unattended=True)
        with patch('builtins.input', return_value=''):
            self.assertEqual(swarm.choose_chat_identity(None, 'entra'), 'entra')

    def test_declining_preparation_does_not_write_state_or_call_docker(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN command_line.deployment_command() runs.
        THEN declining preparation does not write state or call docker.
        """
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'settings.json'
            path.write_text('{"settings":{"MCP_IDENTITY_MODE":"native_single_user"}}')
            with patch.object(swarm,'load_configuration',return_value=configuration()), patch.object(swarm,'state_path',return_value=path), patch.object(swarm,'Docker') as docker, patch.object(swarm,'save_state') as save, patch.object(swarm,'write_json') as write, patch('builtins.input',side_effect=['', 'N']):
                self.assertEqual(command_line.deployment_command(['update','--config',str(path)]),0)
                docker.assert_not_called()
                save.assert_not_called()
                write.assert_not_called()

    @patch('deployment.swarm.concurrency.configure', side_effect=lambda s: s)
    @patch('deployment.swarm.gpu.discover', return_value=[])
    @patch('scripts.deployment.ingress_service.install')
    @patch('scripts.deployment.export_service.install')
    @patch('shared.docling_models.prepare')
    @patch('scripts.deployment.export_manager.Manager', **{'return_value.provision_storage.return_value': True})
    def test_declining_deployment_after_preparation_does_not_change_services(
            self, _storage, prepare_model, _export_service, _ingress_service, _discover, _concurrency):
        """
        GIVEN the swarm deploy case configured with docker.
        WHEN command_line.deployment_command() runs.
        THEN declining deployment after preparation does not change services.
        """
        config=configuration()
        docker=Mock()
        docker.inspect.return_value = None
        def run(*args,**kwargs):
            if args[0]=='info': return json.dumps({'LocalNodeState':'active','ControlAvailable':True,'NodeID':'node'})
            if args[:2]==('node','ls'): return 'node'
            return ''
        docker.run.side_effect=run
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'settings.json'
            path.write_text('{"settings":{"MCP_IDENTITY_MODE":"native_single_user"}}')
            with patch('shared.docling_models.ROOT', Path(directory) / 'models'), patch.object(swarm,'load_configuration',return_value=config), patch.object(swarm,'state_path',return_value=path), patch.object(swarm,'Docker',return_value=docker), patch.object(swarm,'render',return_value=({'services':{'console':{'image':'test'}},'secrets':{}},{},{})), patch.object(swarm,'save_state'), patch.object(swarm,'verify_secrets'), patch.object(swarm,'build_images'), patch.object(swarm,'provision_resources'), patch.object(swarm,'deploy_subset') as deploy, patch.object(swarm,'run_job') as job, patch.object(swarm,'cleanup_replaced_containers') as cleanup, patch('builtins.input',side_effect=['','Y','N','Y','N']):
                self.assertEqual(command_line.deployment_command(['update','--config',str(path)]),0)
                deploy.assert_not_called()
                job.assert_not_called()
                cleanup.assert_not_called()
                prepare_model.assert_any_call('rapidocr-latin')
                self.assertFalse(any(call.args[:2]==('stack','deploy') for call in docker.run.call_args_list))

    def test_docker_streams_output_only_when_requested(self):
        """
        GIVEN the swarm deploy scenario where requested.
        WHEN docker.run() runs.
        THEN docker.run() equals '' and run.call_args.kwargs['capture_output'] is false.
        """
        docker = swarm.Docker('test')
        with patch.object(swarm.subprocess, 'run', return_value=Mock(returncode=0, stdout=None)) as run:
            self.assertEqual(docker.run('build', '.', stream=True), '')
            self.assertFalse(run.call_args.kwargs['capture_output'])
            docker.run('service', 'inspect', 'test_console')
            self.assertTrue(run.call_args.kwargs['capture_output'])

    def test_readiness_checks_configured_replicas_and_every_task(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.wait_services() runs.
        THEN clock[0] equals 0.
        """
        for scenario in ('four_healthy', 'zero', 'missing', 'extra', 'starting', 'old_image', 'unhealthy', 'missing_container', 'monitoring'):
            with self.subTest(scenario=scenario):
                replicas = 0 if scenario == 'zero' else 4
                service = {'ID': 'service', 'Spec': {'Name': 'test_worker',
                    'Mode': {'Replicated': {'Replicas': replicas}},
                    'TaskTemplate': {'ContainerSpec': {'Image': 'new'}}}}
                tasks = [{'ID': str(i), 'ServiceID': 'service', 'DesiredState': 'running',
                    'Spec': {'ContainerSpec': {'Image': 'new'}},
                    'Status': {'State': 'running', 'ContainerStatus': {'ContainerID': str(i)}}}
                    for i in range(replicas)]
                containers = [{'Id': str(i), 'State': {'Health': {'Status': 'healthy'}}} for i in range(replicas)]
                if scenario == 'missing': tasks.pop()
                if scenario == 'extra': tasks.append(copy.deepcopy(tasks[-1]))
                if scenario == 'starting': tasks[-1]['Status']['State'] = 'starting'
                if scenario == 'old_image': tasks[-1]['Spec']['ContainerSpec']['Image'] = 'old'
                if scenario == 'unhealthy': containers[-1]['State']['Health']['Status'] = 'unhealthy'
                if scenario == 'missing_container': containers.pop()
                if scenario == 'monitoring': service['UpdateStatus'] = {'State': 'updating'}
                def run(*args, **kwargs):
                    if args[:2] == ('service', 'inspect'): return json.dumps([service])
                    if args[:2] == ('node', 'ps'): return ' '.join(t['ID'] for t in tasks)
                    if args[0] == 'inspect': return json.dumps(tasks)
                    if args[:2] == ('container', 'inspect'): return json.dumps(containers)
                    raise AssertionError(args)
                clock = [0]
                def sleep(_): clock[0] += 2
                docker = Mock()
                docker.run.side_effect = run
                with patch.object(swarm.time, 'monotonic', side_effect=lambda: clock[0]), \
                        patch.object(swarm.time, 'sleep', side_effect=sleep), patch('builtins.print'):
                    if scenario in {'four_healthy', 'zero'}:
                        swarm.wait_services(docker, ['test_worker'], 2)
                        self.assertEqual(clock[0], 0)
                    else:
                        with self.assertRaisesRegex(swarm.DeploymentError, 'Timed out waiting for: test_worker'):
                            swarm.wait_services(docker, ['test_worker'], 2)

    def test_restart_loop_reports_progress_and_fails_after_a_minute(self):
        """
        GIVEN the swarm deploy case configured with clock.
        WHEN str() runs.
        THEN restart loop reports progress and fails after a minute.
        """
        clock = [0]
        def run(*args, **kwargs):
            if args[:2] == ('service','inspect'):
                return json.dumps([{'ID':'service','Spec':{'Name':'test_console'},
                    'UpdateStatus':{'State':'updating'}}])
            if args[:2] == ('node','ps'): return 'task'
            if args[0] == 'inspect':
                return json.dumps([{'ID':str(clock[0]),'ServiceID':'service',
                    'DesiredState':'shutdown','Status':{'State':'failed'}}])
            raise AssertionError(args)
        docker = Mock()
        docker.run.side_effect = run
        def sleep(_): clock[0] += 15
        with patch.object(swarm.time,'monotonic',side_effect=lambda: clock[0]), patch.object(swarm.time,'sleep',side_effect=sleep), patch('builtins.print') as output:
            with self.assertRaisesRegex(swarm.DeploymentError, 'test_console: restart loop'):
                swarm.wait_services(docker,['test_console'],600)
        self.assertEqual(clock[0],60)
        self.assertGreaterEqual(output.call_count,4)
        self.assertIn('task exits/failures observed',str(output.call_args_list))

    def test_old_failures_do_not_trigger_restart_loop_and_timeout_names_pending_service(self):
        """
        GIVEN the swarm deploy case configured with clock.
        WHEN range() runs.
        THEN the assertions verify old failures do not trigger restart loop and timeout
          names pending service.
        """
        clock = [0]
        def run(*args, **kwargs):
            if args[:2] == ('service','inspect'):
                return json.dumps([{'ID':'service','Spec':{'Name':'test_console'},
                    'UpdateStatus':{'State':'updating'}}])
            if args[:2] == ('node','ps'): return 'old'
            if args[0] == 'inspect':
                return json.dumps([{'ID':str(i),'ServiceID':'service',
                    'DesiredState':'shutdown','Status':{'State':'failed'}} for i in range(5)])
            raise AssertionError(args)
        docker = Mock()
        docker.run.side_effect = run
        def sleep(_): clock[0] += 15
        with patch.object(swarm.time,'monotonic',side_effect=lambda: clock[0]), patch.object(swarm.time,'sleep',side_effect=sleep), patch('builtins.print'):
            with self.assertRaisesRegex(swarm.DeploymentError, 'Timed out waiting for: test_console'):
                swarm.wait_services(docker,['test_console'],75)

    def test_cleanup_removes_only_retired_containers_of_ongoing_stack_services(self):
        """
        GIVEN the swarm deploy case configured with containers and docker.
        WHEN swarm.cleanup_replaced_containers() runs.
        THEN cleanup removes only retired containers of ongoing stack services.
        """
        def container(name, service, status='exited'):
            return {'Id': name, 'State': {'Status': status}, 'Config': {'Labels': {
                'com.docker.swarm.service.name': service,
                'com.docker.swarm.task.id': name+'-task'}}}
        containers = [container('old','test_console'),
                      container('running','test_console','running'),
                      container('pending','test_console','created'),
                      container('missing-task','test_console'),
                      container('job','test_one-time-db-migrate'),
                      container('other','another_console'),
                      container('standalone','')]
        docker = Mock()
        docker.run.side_effect = ['ids', json.dumps(containers), json.dumps([
            {'ID':'old-task','DesiredState':'shutdown'},
            {'ID':'pending-task','DesiredState':'running'}]), 'old']
        swarm.cleanup_replaced_containers(docker, configuration(),
            {'services': {'console': {}, 'one-time-db-migrate': {}}})
        self.assertEqual(docker.run.call_args.args, ('container','rm','old'))

    def test_cleanup_without_old_containers_does_not_remove_anything(self):
        """
        GIVEN the swarm deploy case configured with docker.
        WHEN swarm.cleanup_replaced_containers() runs.
        THEN cleanup without old containers does not remove anything.
        """
        docker = Mock()
        docker.run.return_value = ''
        swarm.cleanup_replaced_containers(docker, configuration(), {'services': {'console': {}}})
        docker.run.assert_called_once_with('ps','-aq','--filter','label=com.docker.swarm.service.name')

    def test_rebuild_bypasses_saved_images_and_next_update_reuses_result(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN set() equals {'console', 'fastembed'} and len() equals 3.
        """
        config = configuration()
        full, builds, _ = swarm.render(config)
        names = ('console', 'fastembed', 'postgres')
        original = {name: full['services'][name] for name in names}
        builds = {name: build for name, build in builds.items() if name in names}
        self.assertEqual(set(builds), {'console', 'fastembed'})
        config['images'] = {name: 'cached-' + name for name in names}
        launcher_hash = swarm.digest(b'cached launcher')
        config['image_inputs'] = {name: swarm.digest('source' + (launcher_hash if name == 'console' else '')) for name in builds}
        docker = Mock()
        docker.run.return_value = '\n'.join(config['images'].values())
        docker.inspect.side_effect = lambda kind, name: None if '-runtime:' in name else {'Id': 'same-image-content', 'Config': {'Entrypoint': ['original-command']}}
        with tempfile.TemporaryDirectory() as directory, patch.object(swarm, 'ROOT', Path(directory)), patch.object(swarm, 'source_fingerprint', return_value='source'), patch('scripts.deployment.launcher_artifact.load_launcher', return_value=(b'cached launcher', launcher_hash)):
            work = Path(directory) / '.local/swarm/build'
            work.mkdir(parents=True)
            (work / 'secret-entrypoint').write_bytes(b'cached launcher')
            (work / 'launcher.version').write_text(launcher_hash)
            stack = {'services': copy.deepcopy(original)}
            swarm.build_images(docker, config, stack, builds, rebuild=True)
            commands = [call.args for call in docker.run.call_args_list if call.args[0] == 'build']
            self.assertEqual(len(commands), 3)  # Two local images and Console's adapter.
            self.assertTrue(all('--no-cache' not in command for command in commands))
            for name in builds:
                self.assertIn('-rebuild-', stack['services'][name]['image'])
            self.assertNotIn('-rebuild-', stack['services']['postgres']['image'])
            rebuilt_images = dict(config['images'])
            docker.reset_mock()
            docker.run.return_value = '\n'.join(rebuilt_images.values())
            swarm.build_images(docker, config, {'services': copy.deepcopy(original)}, builds)
            docker.inspect.assert_not_called()
            self.assertEqual(config['images'], rebuilt_images)

    def test_native_secret_interfaces_do_not_use_adapter(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN 'ROKORAG_SECRET_ENV' is absent from service['environment'] and
          service['environment'][key + '_FILE'] equals '/run/secrets/' + key.
        """
        config = configuration()
        config['observability'] = True
        stack, _, _ = swarm.render(config)
        for name, keys in [('postgres', ['POSTGRES_PASSWORD']),
                           ('oauth2-proxy', ['OAUTH2_PROXY_CLIENT_SECRET', 'OAUTH2_PROXY_COOKIE_SECRET']),
                           ('signoz-authz', ['OAUTH2_PROXY_CLIENT_SECRET', 'OAUTH2_PROXY_COOKIE_SECRET'])]:
            service = stack['services'][name]
            self.assertNotIn('ROKORAG_SECRET_ENV', service['environment'])
            for key in keys:
                self.assertEqual(service['environment'][key + '_FILE'], '/run/secrets/' + key)
                self.assertNotIn(key, service['environment'])
                self.assertIn({'source': key, 'target': key}, service['secrets'])
                self.assertTrue(stack['secrets'][key]['external'])

    def test_upstream_startup_scripts_use_configs_and_existing_secrets(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN service['image'] equals template['services'][name]['image'] and name is
          absent from builds.
        """
        config = configuration()
        config['observability'] = True
        stack, builds, assets = swarm.render(config)
        template = json.loads(swarm.TEMPLATE.read_text())
        for name in ('rabbitmq', 'signoz'):
            with self.subTest(service=name):
                service = stack['services'][name]
                self.assertEqual(service['image'], template['services'][name]['image'])
                self.assertNotIn(name, builds)
                self.assertNotIn('ROKORAG_SECRET_ENV', service['environment'])
                self.assertNotIn('x-rokorag-secret-script', service)
                expected = template['services'][name]['x-rokorag-secret-script']
                for variable, secret in expected.items():
                    self.assertNotIn(variable, service['environment'])
                    self.assertIn({'source': secret, 'target': secret}, service['secrets'])
                    self.assertTrue(stack['secrets'][secret]['external'])
                target = f'/run/configs/rokorag-{name}-start.sh'
                script = next(mount for mount in service['configs'] if mount['target'] == target)
                content = assets[script['source']]
                self.assertEqual(script['source'], 'config_' + swarm.digest(content)[:20])
                self.assertNotIn(b'\r', content)
                self.assertEqual(service['entrypoint'], ['/bin/sh', target])
                self.assertEqual(service['healthcheck'], template['services'][name]['healthcheck'])
                self.assertEqual(service['volumes'][0]['type'], 'volume')
        again, _, again_assets = swarm.render(config)
        self.assertEqual(stack, again)
        self.assertEqual(assets, again_assets)

    def test_startup_script_change_replaces_config_without_changing_image(self):
        """
        GIVEN the swarm deploy case configured with read bytes.
        WHEN swarm.render() runs.
        THEN before['image'] equals after['image'] and before['configs'] differs from
          after['configs'].
        """
        config = configuration()
        original, _, _ = swarm.render(config)
        read_bytes = Path.read_bytes
        def modified(path):
            content = read_bytes(path)
            return content + b'\n# new revision\n' if path.name == 'rabbitmq-start.sh' else content
        with patch.object(Path, 'read_bytes', modified):
            changed, _, _ = swarm.render(config)
        before, after = original['services']['rabbitmq'], changed['services']['rabbitmq']
        self.assertEqual(before['image'], after['image'])
        self.assertNotEqual(before['configs'], after['configs'])

    def test_startup_script_secret_mapping_must_match_environment(self):
        """
        GIVEN the swarm deploy case configured with template.
        WHEN swarm.render() runs.
        THEN startup script secret mapping must match environment.
        """
        template = json.loads(swarm.TEMPLATE.read_text())
        template['services']['rabbitmq']['x-rokorag-secret-script']['RABBITMQ_DEFAULT_PASS'] = 'OTHER_PASSWORD'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'stack.json'
            path.write_text(json.dumps(template))
            with patch.object(swarm, 'TEMPLATE', path):
                with self.assertRaisesRegex(swarm.DeploymentError, 'secret mapping'):
                    swarm.render(configuration())

    def test_startup_script_services_replace_cached_adapter_without_building(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN config['images'] equals upstream and any() is false.
        """
        config = configuration()
        config['observability'] = True
        stack, _, _ = swarm.render(config)
        names = ('rabbitmq', 'signoz')
        stack['services'] = {name: stack['services'][name] for name in names}
        upstream = {name: stack['services'][name]['image'] for name in names}
        config['images'].update({name: 'old-adapter:' + name for name in names})
        config['image_inputs'] = {name: 'old-adapter-signature' for name in names}
        docker = Mock()
        docker.run.return_value = '\n'.join(config['images'].values())
        docker.inspect.return_value = {'Id': 'upstream', 'Config': {}}
        with patch('scripts.deployment.launcher_artifact.load_launcher', side_effect=AssertionError('No launcher needed')):
            swarm.build_images(docker, config, stack, {})
        self.assertEqual(config['images'], upstream)
        self.assertFalse(any(call.args[0] in {'build', 'rmi'} for call in docker.run.call_args_list))

    def test_unexplained_adapter_is_rejected(self):
        """
        GIVEN the swarm deploy case configured with template.
        WHEN swarm.render() runs.
        THEN unexplained adapter is rejected.
        """
        template = json.loads(swarm.TEMPLATE.read_text())
        del template['services']['console']['x-rokorag-secret-wrapper']
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'stack.json'
            path.write_text(json.dumps(template))
            with patch.object(swarm, 'TEMPLATE', path):
                with self.assertRaisesRegex(swarm.DeploymentError, 'console:.*explanation'):
                    swarm.render(configuration())

    def test_native_secret_service_replaces_cached_wrapper_with_upstream_image(self):
        """
        GIVEN swarm deploy with upstream image.
        WHEN swarm.render() runs.
        THEN build receives no calls and stack['services']['postgres']['image'] equals
          upstream.
        """
        config = configuration()
        stack, _, _ = swarm.render(config)
        stack['services'] = {'postgres': stack['services']['postgres']}
        upstream = stack['services']['postgres']['image']
        config['images']['postgres'] = 'old-wrapper:cached'
        config['image_inputs'] = {'postgres': 'old-signature'}
        docker = Mock()
        docker.run.return_value = 'old-wrapper:cached'
        docker.inspect.return_value = {'Id': 'upstream', 'Config': {}}
        with patch.object(swarm.subprocess, 'run') as build:
            swarm.build_images(docker, config, stack, {})
            build.assert_not_called()
        self.assertEqual(stack['services']['postgres']['image'], upstream)
        self.assertNotIn('rokorag-secret-entrypoint', str(stack['services']['postgres']['healthcheck']))
        self.assertFalse(any(call.args[0] == 'build' for call in docker.run.call_args_list))

    def test_editable_settings_and_state_roundtrip_without_bookkeeping_leak(self):
        """
        GIVEN the swarm deploy case configured with document.
        WHEN swarm.save_state() runs.
        THEN settings.read_bytes() equals original and 'settings' is absent from
          json.loads().
        """
        document=json.loads(swarm.DEFAULT_CONFIG.read_text())
        document['settings']['MCP_IDENTITY_MODE']='native_single_user'
        with tempfile.TemporaryDirectory() as directory:
            settings=Path(directory)/'development.json'
            saved=Path(directory)/'state.json'
            settings.write_text(json.dumps(document))
            original=settings.read_bytes()
            with patch.object(swarm,'state_path',return_value=saved):
                config=swarm.load_configuration(settings)
                config['images']={'console':'test:hash'}
                config['secrets']={'PASSWORD':{'name':'secret-reference'}}
                swarm.save_state(saved,config)
                self.assertEqual(settings.read_bytes(),original)
                self.assertNotIn('settings',json.loads(saved.read_text()))
                restored=swarm.load_configuration(settings)
                self.assertEqual(restored['images'],config['images'])
                self.assertEqual(restored['secrets'],config['secrets'])
                self.assertEqual(restored['settings'],config['settings'])

    def test_legacy_settings_can_be_validated_after_interactive_identity_selection(self):
        """
        GIVEN the swarm deploy case configured with document.
        WHEN swarm.read_settings() runs.
        THEN the expected value equals 'native_single_user' and 'MCP_IDENTITY_MODE' is
          absent from json.loads(path.read_text())['settings'].
        """
        document=json.loads(swarm.DEFAULT_CONFIG.read_text())
        document['settings'].pop('MCP_IDENTITY_MODE', None)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'settings.json'
            path.write_text(json.dumps(document))
            self.assertEqual(swarm.read_settings(path, identity_mode='native_single_user')
                             ['settings']['MCP_IDENTITY_MODE'], 'native_single_user')
            self.assertNotIn('MCP_IDENTITY_MODE', json.loads(path.read_text())['settings'])
            with self.assertRaisesRegex(swarm.DeploymentError, 'MCP_IDENTITY_MODE'):
                swarm.read_settings(path)

    def test_bad_port_error_includes_field_and_corrective_guidance(self):
        """
        GIVEN the swarm deploy case configured with document.
        WHEN swarm.read_settings() runs.
        THEN bad port error includes field and corrective guidance.
        """
        document=json.loads(swarm.DEFAULT_CONFIG.read_text())
        document['settings']['MCP_IDENTITY_MODE']='native_single_user'
        document['settings']['KEYCLOAK_HOST_PORT']='not-a-port'
        with tempfile.TemporaryDirectory() as directory:
            settings=Path(directory)/'settings.json'
            settings.write_text(json.dumps(document))
            with self.assertRaisesRegex(swarm.DeploymentError,r'settings.KEYCLOAK_HOST_PORT.*1 to 65535'):
                swarm.read_settings(settings)

    def test_settings_reject_substitution_expressions(self):
        """
        GIVEN the swarm deploy case configured with document.
        WHEN swarm.read_settings() runs.
        THEN the assertions verify settings reject substitution expressions.
        """
        document=json.loads(swarm.DEFAULT_CONFIG.read_text())
        document['settings']['MCP_IDENTITY_MODE']='native_single_user'
        document['settings']['KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME']='${SOME_VARIABLE}'
        with tempfile.TemporaryDirectory() as directory:
            settings=Path(directory)/'settings.json'
            settings.write_text(json.dumps(document))
            with self.assertRaisesRegex(swarm.DeploymentError,'literal string'):
                swarm.read_settings(settings)

    def test_changing_saved_target_cannot_silently_reuse_installation_state(self):
        """
        GIVEN the swarm deploy case configured with document.
        WHEN swarm.save_state() runs.
        THEN changing saved target cannot silently reuse installation state.
        """
        document=json.loads(swarm.DEFAULT_CONFIG.read_text())
        document['settings']['MCP_IDENTITY_MODE']='native_single_user'
        with tempfile.TemporaryDirectory() as directory:
            settings=Path(directory)/'settings.json'
            saved=Path(directory)/'state.json'
            settings.write_text(json.dumps(document))
            with patch.object(swarm,'state_path',return_value=saved):
                config=swarm.load_configuration(settings)
                swarm.save_state(saved,config)
                document['stack']='another-installation'
                document['settings'].pop('STACK_NAME', None)
                settings.write_text(json.dumps(document))
                with self.assertRaisesRegex(swarm.DeploymentError,'differs from this installation'):
                    swarm.load_configuration(settings)

    def test_every_editable_setting_has_administrator_guidance(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.setting_help() runs.
        THEN every editable setting has administrator guidance.
        """
        config=json.loads(swarm.DEFAULT_CONFIG.read_text())
        for key in config['settings']:
            with self.subTest(key=key):
                self.assertGreater(len(swarm.setting_help(key)),60)

    def test_missing_docker_object_returns_none(self):
        """
        GIVEN the swarm deploy case configured with docker.
        WHEN docker.inspect() runs.
        THEN missing docker object returns none.
        """
        docker = swarm.Docker('test')
        with patch.object(docker,'run',return_value='[]'):
            self.assertIsNone(docker.inspect('secret','absent'))

    def test_source_hash_tracks_shared_code_without_unrelated_rebuild(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.source_fingerprint() runs.
        THEN original equals swarm.source_fingerprint() and original differs from
          swarm.source_fingerprint().
        """
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'Dockerfile').write_text('FROM python:3.13\nCOPY console shared /app/\n')
            for name in ('console','shared','unrelated'):
                (root/name).mkdir()
                (root/name/'code.py').write_text('original')
            build={'context':directory,'dockerfile':'Dockerfile'}
            original=swarm.source_fingerprint(build)
            (root/'console/node_modules').mkdir()
            (root/'console/node_modules/package.js').write_text('local build dependency')
            (root/'unrelated/code.py').write_text('changed')
            self.assertEqual(original,swarm.source_fingerprint(build))
            (root/'shared/code.py').write_text('changed')
            self.assertNotEqual(original,swarm.source_fingerprint(build))

    def test_missing_previously_known_volume_is_not_recreated(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN configuration() runs.
        THEN missing previously known volume is not recreated.
        """
        config=configuration()
        config['volumes']={'data':'original-creation-time'}
        docker=Mock()
        docker.inspect.return_value = None
        docker.run.return_value='[]'
        with self.assertRaisesRegex(swarm.DeploymentError,'restore'):
            swarm.provision_resources(docker,config,{'volumes':{'db':{'name':'data'}}},{})
        self.assertEqual(docker.run.call_count,1)
        self.assertEqual(docker.run.call_args.args[:2],('volume','inspect'))

    def test_render_keeps_credentials_out_of_service_environment(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN render keeps credentials out of service environment.
        """
        stack, builds, assets = swarm.render(configuration())
        console = stack['services']['console']
        self.assertNotIn('DATABASE_URL',console['environment'])
        self.assertIn('POSTGRES_PASSWORD',stack['secrets'])
        self.assertIn('@@SECRET:POSTGRES_PASSWORD@@',console['environment']['ROKORAG_SECRET_ENV'])
        self.assertTrue(all(v['external'] for v in stack['secrets'].values()))
        self.assertIn('console',builds)
        self.assertTrue(assets)

    def test_render_uses_swarm_provider_and_service_labels(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN render uses swarm provider and service labels.
        """
        stack, _, _ = swarm.render(configuration())
        traefik = stack['services']['traefik']
        self.assertIn('--providers.swarm=true',traefik['command'])
        self.assertIn('traefik.enable',traefik['deploy']['labels'])
        self.assertNotIn('@docker',json.dumps(stack))
        self.assertEqual(stack['networks']['rokorag']['driver'],'overlay')
        self.assertNotIn('ports', stack['services']['rabbitmq'])
        for service in stack['services'].values():
            self.assertFalse(any(
                isinstance(mount, dict) and mount.get('type') == 'bind'
                and mount.get('target', '').startswith('/data/rokorag/sources')
                for mount in service.get('volumes', [])
            ))
        self.assertTrue(all('build' not in s and 'depends_on' not in s for s in stack['services'].values()))

    def test_configuration_rejects_inline_secrets(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN configuration rejects inline secrets.
        """
        config = configuration()
        config['settings']['POSTGRES_PASSWORD']='never-persist'
        with self.assertRaisesRegex(swarm.DeploymentError,'credentials'): swarm.render(config)

    def test_missing_required_configuration_fails(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.interpolate() runs.
        THEN missing required configuration fails.
        """
        with self.assertRaisesRegex(swarm.DeploymentError,'REQUIRED'):
            swarm.interpolate('${REQUIRED:?set it}',{})

    def test_secret_mismatch_has_no_mutations(self):
        """
        GIVEN the swarm deploy case configured with docker.
        WHEN swarm.provision_secrets() runs.
        THEN secret mismatch has no mutations.
        """
        docker=Mock()
        docker.inspect.return_value = None
        docker.inspect.side_effect=[None,{'Spec':{'Labels':{'rokorag.fingerprint':'different'}}}]
        with self.assertRaisesRegex(swarm.DeploymentError,'SECRET_SEED_MISMATCH'):
            swarm.provision_secrets(docker,configuration(),{'POSTGRES_PASSWORD':'one','BIFROST_SALT_KEY':'two'})
        docker.run.assert_not_called()

    def test_secrets_pass_through_stdin_and_matching_secrets_reuse(self):
        """
        GIVEN the swarm deploy case configured with docker.
        WHEN swarm.provision_secrets() runs.
        THEN 'sentinel-value' is absent from args and kwargs['input'] equals
          'sentinel-value'.
        """
        docker=Mock()
        docker.inspect.return_value = None
        docker.inspect.return_value=None
        config=configuration()
        swarm.provision_secrets(docker,config,{'POSTGRES_PASSWORD':'sentinel-value'})
        args,kwargs=docker.run.call_args
        self.assertNotIn('sentinel-value',args)
        self.assertEqual(kwargs['input'],'sentinel-value')
        docker.reset_mock()
        docker.inspect.return_value={'Spec':{'Labels':{'rokorag.fingerprint':config['secrets']['POSTGRES_PASSWORD']['fingerprint']}}}
        swarm.provision_secrets(docker,config,{'POSTGRES_PASSWORD':'sentinel-value'})
        docker.run.assert_not_called()

    def test_unchanged_update_does_not_deploy(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN unchanged update does not deploy.
        """
        config=configuration()
        stack,_,_=swarm.render(config)
        config['service_fingerprints']={'console':swarm.digest(json.dumps(stack['services']['console'],sort_keys=True))}
        docker=Mock()
        docker.inspect.return_value = None
        with patch.object(swarm,'wait_services'):
            swarm.deploy_subset(docker,config,stack,['console'],1)
        docker.run.assert_not_called()

    def test_console_change_only_updates_console(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN console change only updates console.
        """
        config=configuration()
        stack,_,_=swarm.render(config)
        config['service_fingerprints']={n:swarm.digest(json.dumps(s,sort_keys=True)) for n,s in stack['services'].items()}
        stack['services']['console']['image']='test:changed'
        docker=Mock()
        docker.inspect.return_value = None
        with patch.object(swarm,'wait_services'):
            swarm.deploy_subset(docker,config,stack,['console','postgres'],1)
        payload=json.loads(docker.run.call_args.kwargs['input'])
        self.assertEqual(set(payload['services']),{'console'})

    def test_failed_update_does_not_record_success(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN failed update does not record success.
        """
        config=configuration()
        stack,_,_=swarm.render(config)
        with patch.object(swarm,'wait_services',side_effect=swarm.DeploymentError('failed')):
            with self.assertRaises(swarm.DeploymentError): swarm.deploy_subset(Mock(),config,stack,['console'],1)
        self.assertNotIn('console',config['service_fingerprints'])

    def test_completed_migration_is_not_repeated(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.render() runs.
        THEN completed migration is not repeated.
        """
        config=configuration()
        stack,_,_=swarm.render(config)
        config['completed_jobs']['one-time-db-migrate']=swarm.digest(json.dumps(stack['services']['one-time-db-migrate'],sort_keys=True))
        docker=Mock()
        docker.inspect.return_value = None
        swarm.run_job(docker,config,stack,'one-time-db-migrate',1)
        docker.run.assert_not_called()

    def test_bind_path_translation(self):
        """
        GIVEN the swarm deploy fixtures used by this case.
        WHEN swarm.linux_bind() runs.
        THEN swarm.linux_bind() equals '/run/desktop/mnt/host/d/testdata'.
        """
        self.assertEqual(swarm.linux_bind('D:/testdata'),'/run/desktop/mnt/host/d/testdata')


if __name__=='__main__': unittest.main()
