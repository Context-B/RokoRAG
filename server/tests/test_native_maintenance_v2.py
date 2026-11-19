import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from shared import native_enrollment as enrollment
from deployment.swarm import native_credentials as credentials
from scripts.deployment import docker_operations as ops


@pytest.mark.parametrize('runtime_name', ['runtime-8f176306af04041560bd', 'runtime with space%'])
def test_timer_uses_unquoted_working_directory_and_quoted_command(tmp_path, monkeypatch, runtime_name):
    """
    GIVEN native maintenance v2 with the supplied runtime name cases.
    WHEN credentials.install_timer() runs.
    THEN timer uses unquoted working directory and quoted command.
    """
    from pathlib import PurePosixPath
    from types import SimpleNamespace
    settings = tmp_path / 'settings.json'
    settings.write_text(json.dumps({'stack': 'rokorag'}))
    root = PurePosixPath('/opt/rokorag') / runtime_name
    real_path = credentials.Path
    def path(value):
        if value == credentials.__file__:
            return SimpleNamespace(resolve=lambda: SimpleNamespace(parents=[None, None, root]))
        return real_path(value)
    monkeypatch.setattr(credentials, 'Path', path)
    monkeypatch.setattr(credentials, 'os', SimpleNamespace(name='posix', geteuid=lambda: 0))
    written = {}
    monkeypatch.setattr(credentials, 'atomic_write', lambda target, value: written.update({target.name: value}))
    commands = Mock()
    monkeypatch.setattr(credentials, 'subprocess', SimpleNamespace(run=commands))
    credentials.install_timer(settings)
    service = written['rokorag-maintain-rokorag.service']
    escaped_root = str(root).replace('%', '%%')
    assert f'WorkingDirectory={escaped_root}\n' in service
    assert f'ExecStart="{escaped_root}/.venv/bin/python" -m scripts.maintain --config "' in service
    assert 'Unit=rokorag-maintain-rokorag.service\n' in written['rokorag-maintain-rokorag.timer']
    assert commands.call_args_list[0].args[0] == ['systemctl', 'daemon-reload']
    assert commands.call_args_list[1].args[0] == ['systemctl', 'enable', '--now', 'rokorag-maintain-rokorag.timer']


def test_disk_full_keeps_previously_committed_identity(tmp_path, monkeypatch):
    """
    GIVEN the native maintenance v2 case configured with target.
    WHEN pytest.raises() runs.
    THEN disk full keeps previously committed identity.
    """
    target = tmp_path / 'identity.json'
    target.write_text('previous identity')
    monkeypatch.setattr(enrollment.os, 'fsync', Mock(side_effect=OSError('disk full')))
    with pytest.raises(OSError):
        enrollment.atomic_write(target, 'new identity')
    assert target.read_text() == 'previous identity'
    assert list(tmp_path.iterdir()) == [target]


def test_interrupted_replacement_finishes_before_using_keys(tmp_path, monkeypatch):
    """
    GIVEN the native maintenance v2 case configured with staged and real.
    WHEN pytest.raises() runs.
    THEN OSError is raised and (tmp_path / 'identity.json').read_text() equals 'old
      metadata'.
    """
    staged = tmp_path / 'replacement'
    staged.mkdir()
    for role in ('',):
        folder = staged / role
        folder.mkdir(exist_ok=True)
        for name in ('client.pem', 'key.pem'):
            (folder / name).write_text(f'new {role} {name}')
    (staged / 'identity.json').write_text('new metadata')
    (tmp_path / 'identity.json').write_text('old metadata')
    (tmp_path / 'replacement-ready').touch()
    real = enrollment.atomic_write
    count = 0
    def fail(path, content):
        nonlocal count
        count += 1
        if count == 3:
            raise OSError('interrupted')
        real(path, content)
    monkeypatch.setattr(enrollment, 'atomic_write', fail)
    with pytest.raises(OSError):
        enrollment.complete_replacement(tmp_path)
    assert (tmp_path / 'identity.json').read_text() == 'old metadata'
    assert (tmp_path / 'replacement-ready').exists()
    monkeypatch.setattr(enrollment, 'atomic_write', real)
    enrollment.complete_replacement(tmp_path)
    assert (tmp_path / 'identity.json').read_text() == 'new metadata'
    assert (tmp_path / 'key.pem').read_text() == 'new  key.pem'
    assert not staged.exists()


def test_maintenance_retains_rollback_secrets_and_retry_journal(tmp_path, monkeypatch):
    """
    GIVEN the native maintenance v2 case configured with saved and deployed.
    WHEN pytest.raises() runs.
    THEN maintenance retains rollback secrets and retry journal.
    """
    from contextlib import nullcontext
    config = {'stack': 'test', 'docker_context': 'test', 'native_agent': True, 'native_pairing': {'protocol_version': 3, 'retired_secrets': ['rollback', 'unused']}}
    settings = tmp_path / 'settings.json'
    (tmp_path / 'identity.json').write_text('{}')
    saved = tmp_path / 'state.json'
    deployed = tmp_path / 'stack.deployed.json'
    deployed.write_text(json.dumps({'services': {'native-gateway': {}}, 'volumes': {}, 'configs': {}}))
    docker = Mock()
    docker.run.side_effect = lambda *args: 'service' if args[:2] == ('service', 'ls') else ''
    docker.inspect.return_value = {'PreviousSpec': {'TaskTemplate': {'ContainerSpec': {'Secrets': [{'SecretName': 'rollback'}]}}}}
    monkeypatch.setattr(ops, 'load_configuration', lambda _: config)
    monkeypatch.setattr(ops, 'state_path', lambda _: saved)
    monkeypatch.setattr(ops, 'Docker', lambda _: docker)
    monkeypatch.setattr(ops, 'verify_installation_engine', Mock())
    monkeypatch.setattr(credentials, 'installation_lock', lambda _: nullcontext())
    monkeypatch.setattr(credentials, 'identity_directory', lambda _: tmp_path)
    monkeypatch.setattr(credentials, 'prepare', Mock())
    monkeypatch.setattr(credentials, 'attach_runtime', Mock())
    monkeypatch.setattr(credentials, 'verify_network', Mock())
    monkeypatch.setattr(credentials, 'verify_gateway', Mock())
    monkeypatch.setattr(ops, 'provision_resources', Mock())
    update = Mock(side_effect=RuntimeError('service update interrupted'))
    monkeypatch.setattr(ops, 'deploy_subset', update)
    with pytest.raises(RuntimeError):
        credentials.maintain(settings)
    assert saved.exists()
    assert (tmp_path / 'native-pending-stack.json').exists()
    assert not any(c.args[:2] == ('secret', 'rm') for c in docker.run.call_args_list)
    update.side_effect = None
    credentials.maintain(settings)
    assert not (tmp_path / 'native-pending-stack.json').exists()
    docker.run.assert_any_call('secret', 'rm', 'unused')
    assert config['native_pairing']['retired_secrets'] == ['rollback']
    assert all(call.args[3] == ['native-gateway'] for call in update.call_args_list)
    update.reset_mock()
    docker.inspect.return_value = {'Spec': {'Mode': {'Replicated': {'Replicas': 0}}}}
    credentials.maintain(settings)
    update.assert_not_called()
    saved.with_suffix('.stopped.json').write_text('{}')
    change = Mock()
    monkeypatch.setattr(credentials, 'change_endpoint', change)
    credentials.prepare.reset_mock()
    credentials.maintain(settings)
    credentials.prepare.assert_not_called()
    credentials.maintain(settings, native_endpoint='https://new.example:7446')
    change.assert_called_once_with(config, 'https://new.example:7446')
    credentials.prepare.assert_called_once()
    update.assert_not_called()
    assert saved.with_suffix('.stopped.json').exists()


def test_image_load_failure_on_stderr_is_not_treated_as_success(monkeypatch):
    """
    GIVEN the native maintenance v2 fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN image load failure on stderr is not treated as success.
    """
    monkeypatch.setattr(ops.subprocess, 'run', Mock(return_value=Mock(
        returncode=0, stdout='Loaded image: example\n', stderr='Error unpacking image: no space left on device')))
    with pytest.raises(ops.DeploymentError, match='could not unpack'):
        ops.Docker('default').run('image', 'load', '--input', 'images.tar')


def test_endpoint_change_verifies_existing_identity_before_saving(tmp_path, monkeypatch):
    """
    GIVEN the native maintenance v2 case configured with identity and path.
    WHEN pytest.raises() runs.
    THEN enrollment.EnrollmentError is raised and json.loads() equals identity.
    """
    identity = {'endpoint':'https://old.example:7446', 'root':'pinned-root',
                'server_name':'stable.rokorag.invalid', 'controller_id':'same-id'}
    path = tmp_path / 'identity.json'
    path.write_text(json.dumps(identity))
    monkeypatch.setattr(credentials, 'identity_directory', lambda _: tmp_path)
    client = Mock()
    monkeypatch.setattr(enrollment, 'Client', client)
    client.return_value.request.side_effect = enrollment.EnrollmentError('wrong TLS identity')
    with pytest.raises(enrollment.EnrollmentError):
        credentials.change_endpoint({}, 'https://new.example:7446')
    assert json.loads(path.read_text()) == identity
    client.return_value.request.side_effect = None
    credentials.change_endpoint({}, 'https://new.example:7446')
    assert json.loads(path.read_text()) == {**identity, 'endpoint':'https://new.example:7446'}
    assert client.call_args.args[0]['root'] == 'pinned-root'
    client.return_value.request.assert_called_with('GET', 'status')


def test_topology_rejects_unexpected_gateway_network_members():
    """
    GIVEN the native maintenance v2 case configured with docker.
    WHEN pytest.raises() runs.
    THEN topology rejects unexpected gateway network members.
    """
    docker = Mock()
    docker.run.return_value = 'gateway parser'
    def inspect(kind, name):
        if kind == 'network': return {'Id':'private', 'Attachable':False}
        return {'Spec':{'Name': 'test_native-gateway' if name == 'gateway' else 'test_docling',
                        'TaskTemplate':{'Networks':[{'Target':'private'}]}}}
    docker.inspect.side_effect = inspect
    with pytest.raises(enrollment.EnrollmentError, match='Unexpected service.*docling'):
        credentials.verify_network(docker, {'stack':'test'})
    docker.run.return_value = 'gateway'
    credentials.verify_network(docker, {'stack':'test'})
