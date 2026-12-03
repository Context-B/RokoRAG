"""Exercise host administrator setup, realm settings, and recovery decisions.

Pytest runs these scenarios with simulated Docker and identity-provider
responses so they can check setup prompts and saved state offline.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
import json
from unittest.mock import Mock

import pytest

from console.services.identity_bootstrap_service import IdentityBootstrapState, KeycloakAdminClient, LocalIdentityInput, IdentityBootstrapError
from console.services.identity_install import initial_instance_name, provision
from scripts.setup.administrator import ensure_administrator


CONFIG = {'stack': 'customer', 'settings': {'CONSOLE_PUBLIC_URL': 'https://rag.example.test'}}


def test_named_instance_resumes_without_overwriting_an_operator_rename():
    """GIVEN a fresh realm, WHEN naming resumes, THEN the saved display name wins even after an operator edit."""
    realm = {'displayName': 'RokoRAG', 'attributes': {'other': 'kept'}}
    admin = Mock()

    def realm_request(method, path, payload=None, *, expected):
        """Model Keycloak's partial realm update and return the resulting representation."""
        if method == 'PUT':
            realm.update(payload)
            return 204, None
        return 200, realm

    admin._request.side_effect = realm_request
    assert initial_instance_name(admin, {})['name'] == ''
    for invalid in ('  ', 'vm:1'):
        with pytest.raises(ValueError):
            initial_instance_name(admin, {'name': invalid})
    assert initial_instance_name(admin, {'name': ' RokoRAG '})['name'] == 'RokoRAG'
    assert initial_instance_name(admin, {})['name'] == 'RokoRAG'
    assert realm['attributes']['other'] == 'kept'
    realm['displayName'] = 'Operator rename'
    assert initial_instance_name(admin, {'name': 'Old setup choice'})['name'] == 'Operator rename'


@pytest.fixture(autouse=True)
def maintenance_transport(monkeypatch):
    """Setup interaction tests stub the host boundary; job isolation is tested separately."""
    def call(docker, config, action, values=None):
        return json.loads(docker.run('maintenance', action, input=json.dumps(values or {})))
    def recover(docker, config, values):
        return call(docker, config, 'recover-advanced', values)
    monkeypatch.setattr('scripts.deployment.identity_maintenance.call', call)
    monkeypatch.setattr('scripts.deployment.identity_maintenance.recover', recover)


@pytest.mark.parametrize('offline,fail_job', [(False, False), (True, False), (True, True)])
def test_advanced_host_recovery_uses_stdin_and_cleans_temporary_resources(monkeypatch, offline, fail_job):
    """
    GIVEN administrator setup with the supplied offline, fail job cases.
    WHEN pytest.raises() runs.
    THEN advanced host recovery uses stdin and cleans temporary resources.
    """
    from scripts.setup.administrator import recovery_command
    from scripts.deployment import docker_operations as ops
    calls = []
    def run(*args, **kwargs):
        calls.append((args, kwargs))
        if args[:2] == ('service', 'inspect'):
            return json.dumps([{'Spec': {'Mode': {'Replicated': {'Replicas': 1}}, 'TaskTemplate': {
                'ContainerSpec': {'Image': 'test/keycloak', 'Env': ['KC_DB=postgres'], 'Secrets': []},
                'Networks': [{'Target': 'private-network'}]}}}])
        if args[:2] == ('service', 'ps'):
            return 'Shutdown' if args[2] == 'customer_keycloak' else ('Failed' if fail_job else 'Complete')
        if args[:2] == ('service', 'rm') and fail_job:
            raise RuntimeError('Simulated removal failure')
        if args[0] == 'ps':
            return 'console-container'
        if args[0] == 'maintenance':
            return json.dumps({'status': 'advanced_repaired'})
        return ''
    monkeypatch.setattr('builtins.input', lambda _: 'yes')
    monkeypatch.setattr(ops, 'load_configuration', lambda _: CONFIG)
    monkeypatch.setattr(ops, 'Docker', lambda _: type('Docker', (), {'run': staticmethod(run)})())
    monkeypatch.setattr(ops, 'wait_services', lambda *args: None)
    if fail_job:
        with pytest.raises(RuntimeError, match='removal failure'):
            recovery_command(['--offline'])
        assert any(args[:3] == ('service', 'scale', 'customer_keycloak=1') for args, _ in calls)
        assert any(args[:2] == ('secret', 'rm') for args, _ in calls)
        assert not any(args[0] == 'exec' for args, _ in calls)
        return
    assert recovery_command(['--offline'] if offline else []) == 0
    invocation, options = next(c for c in calls if c[0][0] == 'maintenance')
    assert invocation[-1] == 'recover-advanced'
    values = json.loads(options['input'])
    if offline:
        assert values['client_secret'] not in ' '.join(invocation)
        assert any(args[:2] == ('secret', 'rm') for args, _ in calls)
        assert any(args[:3] == ('service', 'scale', 'customer_keycloak=1') for args, _ in calls)
    else:
        assert values == {}
        assert not any(args[0] == 'service' for args, _ in calls)


def test_advanced_host_recovery_cancel_is_non_mutating(monkeypatch):
    """
    GIVEN the administrator setup case configured with docker.
    WHEN recovery_command() runs.
    THEN advanced host recovery cancel is non mutating.
    """
    from scripts.setup.administrator import recovery_command
    from scripts.deployment import docker_operations as ops
    docker = Mock()
    monkeypatch.setattr('builtins.input', lambda _: 'no')
    monkeypatch.setattr(ops, 'load_configuration', lambda _: CONFIG)
    monkeypatch.setattr(ops, 'Docker', lambda _: docker)
    assert recovery_command([]) == 1
    docker.run.assert_not_called()


@pytest.mark.parametrize('providers,users,expected', [
    ([], [], 'empty'),
    ([], [{'id': 'disabled', 'enabled': False}], 'existing'),
    ([{'providerId': 'ldap'}], [], 'federated_empty'),
])
def test_recovery_inventory_counts_disabled_accounts_and_federation(providers, users, expected):
    """
    GIVEN administrator setup with the supplied providers, users, expected cases.
    WHEN keycloak.local_recovery_inventory() runs.
    THEN recovery inventory counts disabled accounts and federation.
    """
    keycloak = KeycloakAdminClient('http://keycloak:8080', 'bootstrap', 'secret')
    keycloak._request = Mock(side_effect=[(200, {}), (200, []), (200, providers), (200, users)])
    assert keycloak.local_recovery_inventory() == expected


def test_empty_completed_local_install_offers_recovery_without_mutation():
    """
    GIVEN the administrator setup fixtures used by this case.
    WHEN provision() runs.
    THEN provision(service, 'status')['status'] equals 'local_recovery_required' and
      service.recover_empty_local receives no calls.
    """
    service = Mock()
    service.get_state.return_value = IdentityBootstrapState(status='complete', identity_mode='local')
    service.keycloak.local_recovery_inventory.return_value = 'empty'
    assert provision(service, 'status')['status'] == 'local_recovery_required'
    service.recover_empty_local.assert_not_called()
    service.repository.begin_local_recovery.assert_not_called()


def test_failed_inventory_is_not_an_empty_realm():
    """
    GIVEN the administrator setup fixtures used by this case.
    WHEN provision() runs.
    THEN failed inventory is not an empty realm.
    """
    service = Mock()
    service.keycloak.local_recovery_inventory.side_effect = RuntimeError('private response')
    assert provision(service, 'status') == {'status': 'identity_lookup_failed'}
    service.recover_empty_local.assert_not_called()


def test_recovery_does_not_adopt_an_unrelated_account_with_the_same_username():
    """
    GIVEN administrator setup with the same username.
    WHEN pytest.raises() runs.
    THEN recovery does not adopt an unrelated account with the same username.
    """
    keycloak = KeycloakAdminClient('http://keycloak:8080', 'bootstrap', 'secret')
    keycloak._request = Mock(return_value=(200, [{'id': 'unrelated', 'username': 'admin'}]))
    with pytest.raises(IdentityBootstrapError, match='another account'):
        keycloak.recovery_account_subject({'username': 'admin', 'marker': 'pending-recovery'})


def test_recovery_rechecks_eligibility_before_changing_the_grant_record():
    """
    GIVEN the administrator setup fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN IdentityBootstrapError is raised and repository.begin_local_recovery receives
      no calls.
    """
    from console.services.identity_bootstrap_service import IdentityBootstrapService
    repository, keycloak = Mock(), Mock()
    repository.get.return_value = IdentityBootstrapState(status='complete', identity_mode='local')
    keycloak.local_recovery_inventory.return_value = 'existing'
    service = IdentityBootstrapService(repository, keycloak, environment='development',
                                       console_public_url='http://localhost:9999', console_client_secret='test')
    with pytest.raises(IdentityBootstrapError, match='no longer eligible'):
        service.recover_empty_local(LocalIdentityInput('admin', 'admin@example.test', 'long-test-password'))
    repository.begin_local_recovery.assert_not_called()


def test_recovery_requires_interactive_credentials():
    """
    GIVEN the administrator setup fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN recovery requires interactive credentials.
    """
    with pytest.raises(ValueError, match='interactively'):
        ensure_administrator(engine('local_recovery_required', 'local'), CONFIG, unattended=True)


@pytest.mark.parametrize('mode,inventory', [('enterprise_oidc', 'empty'), ('local', 'federated')])
def test_saved_or_live_federation_blocks_recovery(mode, inventory):
    """
    GIVEN administrator setup with the supplied mode, inventory cases.
    WHEN provision() runs.
    THEN saved or live federation blocks recovery.
    """
    service = Mock()
    service.get_state.return_value = IdentityBootstrapState(status='complete', identity_mode=mode)
    service.keycloak.local_recovery_inventory.return_value = inventory
    assert provision(service, 'create', {})['status'] == 'federation_repair_required'
    service.recover_empty_local.assert_not_called()


def engine(status='required', mode=None):
    docker = Mock()
    docker.run.side_effect = ['abc123\n', json.dumps({'status': status, 'identity_mode': mode}),
                             *(['{"status":"instance_name","name":""}', '{"status":"instance_name","name":"RokoRAG vm1"}']
                               if status == 'required' and mode is None else []),
                             json.dumps({'status': 'awaiting_login_verification', 'identity_mode': 'local'})]
    return docker


def test_first_install_creates_account_with_private_input_and_prints_login_url(capsys):
    """
    GIVEN administrator setup with private input and prints login URL.
    WHEN ensure_administrator() runs.
    THEN args equals ('maintenance', 'create') and json.loads() equals the expected
      value.
    """
    docker = engine()
    read = Mock(side_effect=['  ', 'bad:name', ' RokoRAG vm1 ', 'admin', 'admin@example.test'])
    password = Mock(return_value='test-password-long-enough')
    ensure_administrator(docker, CONFIG, read=read, password=password)
    args, kwargs = docker.run.call_args
    assert any(call.args == ('maintenance', 'instance-name') and json.loads(call.kwargs['input']) == {'name': 'RokoRAG vm1'}
               for call in docker.run.call_args_list)
    assert args == ('maintenance', 'create')
    assert json.loads(kwargs['input']) == {'username': 'admin', 'email': 'admin@example.test', 'password': 'test-password-long-enough'}
    assert 'test-password' not in str(args)
    output = capsys.readouterr().out
    assert CONFIG['settings']['CONSOLE_PUBLIC_URL'] in output
    assert 'test-password' not in output


@pytest.mark.parametrize('status,mode', [('complete', 'local'), ('complete', 'enterprise_oidc'), ('awaiting_login_verification', 'local')])
def test_existing_configuration_never_prompts_or_recreates_account(status, mode):
    """
    GIVEN administrator setup with the supplied status, mode cases.
    WHEN ensure_administrator() runs.
    THEN existing configuration never prompts or recreates account.
    """
    docker = engine(status, mode)
    read, password = Mock(), Mock()
    ensure_administrator(docker, CONFIG, unattended=True, read=read, password=password)
    read.assert_not_called()
    password.assert_not_called()
    assert docker.run.call_count == 2


def test_no_auth_upgrade_creates_account_and_password_confirmation_retries():
    """
    GIVEN the administrator setup case configured with docker and password.
    WHEN ensure_administrator() runs.
    THEN no auth upgrade creates account and password confirmation retries.
    """
    docker = engine(mode='no_auth')
    password = Mock(side_effect=['different', 'mismatch', 'short', 'short', 'correct-password', 'correct-password'])
    ensure_administrator(docker, CONFIG, read=Mock(side_effect=['admin', 'admin@example.test']), password=password)
    assert password.call_count == 6
    assert json.loads(docker.run.call_args.kwargs['input'])['password'] == 'correct-password'


def test_unattended_new_install_requires_interactive_setup():
    """
    GIVEN the administrator setup case configured with docker.
    WHEN pytest.raises() runs.
    THEN unattended new install requires interactive setup.
    """
    docker = engine()
    with pytest.raises(ValueError, match='interactively'):
        ensure_administrator(docker, CONFIG, unattended=True)
    assert docker.run.call_count == 2


def test_server_side_recheck_preserves_account_if_another_setup_finished():
    """
    GIVEN the administrator setup fixtures used by this case.
    WHEN provision() runs.
    THEN server side recheck preserves account if another setup finished.
    """
    service = Mock()
    service.get_state.return_value = IdentityBootstrapState(status='awaiting_login_verification', identity_mode='local',
                                                          identity_admin_auto_assign=True)
    result = provision(service, 'create', {'username': 'new', 'email': 'new@example.test', 'password': 'different'})
    assert result['status'] == 'awaiting_login_verification'
    service.configure_local.assert_not_called()


def test_interrupted_federation_is_not_replaced():
    """
    GIVEN the administrator setup fixtures used by this case.
    WHEN provision() runs.
    THEN interrupted federation is not replaced.
    """
    service = Mock()
    service.get_state.return_value = IdentityBootstrapState(status='failed', identity_mode='enterprise_oidc')
    assert provision(service, 'create', {})['status'] == 'federation_repair_required'
    service.configure_local.assert_not_called()


def test_keycloak_creates_password_and_admin_group_together():
    """
    GIVEN the administrator setup case configured with Keycloak.
    WHEN keycloak.provision_local_administrator() runs.
    THEN args[0] equals 'POST' and args[2]['groups'] equals ['/rokorag-administrators'].
    """
    keycloak = KeycloakAdminClient('http://keycloak:8080', 'bootstrap', 'secret')
    keycloak._request = Mock(return_value=(200, []))
    keycloak._request_with_headers = Mock(return_value=(201, None, {'Location': '/users/new-id'}))
    keycloak.provision_local_administrator(LocalIdentityInput('admin', 'admin@example.test', 'test-password'))
    args = keycloak._request_with_headers.call_args.args
    assert args[0] == 'POST'
    assert args[2]['groups'] == ['/rokorag-administrators']
    assert args[2]['credentials'] == [{'type': 'password', 'value': 'test-password', 'temporary': True}]
    assert args[2]['requiredActions'] == ['CONFIGURE_TOTP']


def test_retry_never_resets_existing_administrator_password_or_mfa():
    """
    GIVEN the administrator setup case configured with Keycloak.
    WHEN all() runs.
    THEN all() is truthy and keycloak._request_with_headers receives no calls.
    """
    keycloak = KeycloakAdminClient('http://keycloak:8080', 'bootstrap', 'secret')
    keycloak._request = Mock(side_effect=[(200, [{'id': 'existing'}]), (200, [{'path': '/rokorag-administrators'}])])
    keycloak._request_with_headers = Mock()
    keycloak.provision_local_administrator(LocalIdentityInput('admin', 'admin@example.test', 'replacement-password'))
    assert all(call.args[0] == 'GET' for call in keycloak._request.call_args_list)
    keycloak._request_with_headers.assert_not_called()


def test_existing_non_admin_username_is_not_elevated():
    """
    GIVEN the administrator setup case configured with Keycloak.
    WHEN pytest.raises() runs.
    THEN existing non admin username is not elevated.
    """
    keycloak = KeycloakAdminClient('http://keycloak:8080', 'bootstrap', 'secret')
    keycloak._request = Mock(side_effect=[(200, [{'id': 'ordinary'}]), (200, [])])
    with pytest.raises(IdentityBootstrapError, match='Choose another username'):
        keycloak.provision_local_administrator(LocalIdentityInput('ordinary', 'user@example.test', 'password'))
    assert all(call.args[0] == 'GET' for call in keycloak._request.call_args_list)


def test_browser_cannot_create_accounts_through_retired_routes():
    """
    GIVEN the administrator setup fixtures used by this case.
    WHEN client.post() runs.
    THEN browser cannot create accounts through retired routes.
    """
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from console.main import app
    service = Mock()
    service.get_state.return_value = IdentityBootstrapState()
    with patch('console.main.identity_bootstrap_service', return_value=service), TestClient(app) as client:
        page = client.get('/setup')
        assert page.status_code == 200
        assert 'Finish server setup' in page.text
        for route in ('/setup/begin', '/setup/configure'):
            assert client.post(route, data={'identity_mode': 'local'}).status_code == 404
    service.configure_local.assert_not_called()


def test_account_step_runs_after_readiness_and_before_success():
    """
    GIVEN the administrator setup case configured with flow and keys.
    WHEN keys.index() runs.
    THEN account step runs after readiness and before success.
    """
    from scripts.deployment.deploy_workflow import DeploymentWorkflow
    from scripts.deployment.requests import DeploymentRequest
    from pathlib import Path
    flow = DeploymentWorkflow(DeploymentRequest('setup', Path('settings.json')), Mock())
    keys = [step.key for step in flow.steps()]
    assert keys.index('verification') < keys.index('administrator account') < keys.index('record and cleanup')
    assert next(step for step in flow.steps() if step.key == 'administrator account').mutates


def test_backend_failure_does_not_report_success_or_print_password(capsys):
    """
    GIVEN the administrator setup case configured with docker.
    WHEN pytest.raises() runs.
    THEN backend failure does not report success or print password.
    """
    docker = engine()
    docker.run.side_effect = ['abc123', '{"status":"required"}', '{"status":"instance_name","name":"Saved instance"}', '{"status":"error"}']
    with pytest.raises(ValueError, match='could not finish') as error:
        ensure_administrator(docker, CONFIG, read=Mock(side_effect=['admin', 'admin@example.test']),
                             password=Mock(return_value='synthetic-private-password'))
    output = capsys.readouterr().out + str(error.value)
    assert 'synthetic-private-password' not in output
    assert 'Administrator account is ready' not in output
