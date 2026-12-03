"""TDE orchestration and opt-in acceptance of the production startup scripts."""
import json
import os
from pathlib import Path
import subprocess
import time
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from scripts.deployment import tde, docker_operations
from tests.test_swarm_deploy import configuration


def local_docker():
    docker = docker_operations.Docker.__new__(docker_operations.Docker)
    docker.prefix, docker.distribution = ['docker'], None
    return docker


@pytest.mark.skipif(os.name != 'posix', reason='Linux systemd uses absolute POSIX executable paths')
def test_installer_generates_loader_using_installed_service_runtime():
    """GIVEN an installer running from an extracted TAR with the maintenance venv
    WHEN it generates the TDE unit THEN its interpreter and modules both live under /opt.
    """
    runtime = Path('/opt/rokorag/runtime-fixture').absolute()
    venv = runtime / '.venv'
    with patch.object(tde.sys, 'prefix', str(venv)), patch.object(tde.sys, 'executable', str(venv / 'bin/python')), \
         patch.object(tde.subprocess, 'run', return_value=Mock(stdout='run-rokorag-test-tde.mount')):
        loader = tde.units(configuration(), Path('/var/lib/rokorag/installation/settings.json'))[3]
    assert f'WorkingDirectory={runtime}\n' in loader
    assert f'ExecStart="{venv / "bin/python"}" -m scripts.deployment.tde' in loader


@pytest.mark.parametrize('show_stderr', [False, True])
@pytest.mark.parametrize('binary', [False, True])
def test_docker_error_details_never_include_stdout(show_stderr, binary):
    """
    GIVEN tde with the supplied show stderr, binary cases.
    WHEN pytest.raises() runs.
    THEN docker_operations.DeploymentError is raised and detail in str(failure.value)
      equals show_stderr.
    """
    detail, secret = 'Docker mount failed: read-only filesystem', 'key-material-must-not-appear'
    result = Mock(returncode=125, stdout=secret.encode() if binary else secret,
                  stderr=detail.encode() if binary else detail)
    with patch.object(docker_operations.subprocess, 'run', return_value=result):
        with pytest.raises(docker_operations.DeploymentError) as failure:
            local_docker().run('run', '--rm', input=b'' if binary else None, show_stderr=show_stderr)
    assert (detail in str(failure.value)) == show_stderr
    assert secret not in str(failure.value)


def test_key_generation_reports_launch_error_without_key_output(tmp_path):
    """
    GIVEN the tde fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN key generation reports launch error without key output.
    """
    result = Mock(returncode=125, stdout='c2VjcmV0LWtleQ==', stderr='Docker helper mount is unavailable')
    with patch.object(tde, 'verify_mount'), patch.object(tde.os, 'chown', create=True), \
         patch.object(docker_operations.subprocess, 'run', return_value=result):
        with pytest.raises(docker_operations.DeploymentError, match='helper mount is unavailable') as failure:
            tde.generate(local_docker(), 'pinned', tmp_path)
    assert 'c2VjcmV0LWtleQ==' not in str(failure.value)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.environ.get('RUN_TDE_BACKUP_TEST') != '1', reason='Opt-in isolated Docker volume check')
def test_volume_checks_preserve_empty_and_existing_contents():
    """
    GIVEN the tde case configured with docker.
    WHEN docker_operations.render() runs.
    THEN before equals '' and tde.volume_has_data() is false or empty.
    """
    docker = local_docker()
    config = configuration()
    config['native_agent'] = True
    image = docker_operations.render(config)[0]['services']['postgres']['image']
    volume = 'rokorag-tde-probe-' + uuid4().hex
    mount = f'type=volume,source={volume},target=/rokorag-data-check,readonly,volume-nocopy'

    def snapshot():
        return docker.run('run', '--rm', '--network', 'none', '--read-only', '--mount', mount,
            '--entrypoint', '/bin/bash', image, '-ec',
            "find /rokorag-data-check -mindepth 1 -printf '%P %y %m %s %T@\\n'; "
            'find /rokorag-data-check -type f -exec sha256sum {} +', show_stderr=True)

    try:
        docker.run('volume', 'create', volume)
        before = snapshot()
        assert before == ''
        assert not tde.volume_has_data(docker, image, volume)
        assert not tde.volume_has_data(docker, image, volume)
        assert snapshot() == before
        docker.run('run', '--rm', '--network', 'none', '--read-only', '--user', '0',
            '--mount', mount.replace(',readonly', ''),
            '--entrypoint', '/bin/bash', image, '-ec',
            "mkdir /rokorag-data-check/db; printf fixture > /rokorag-data-check/keep.txt", show_stderr=True)
        before = snapshot()
        assert tde.volume_has_data(docker, image, volume)
        stack = {'services': {'postgres': {'image': image, 'environment': {'PGDATA': '/var/lib/postgresql/18/docker'}}},
                 'volumes': {'postgres_data': {'name': volume}}}
        keys = Mock()
        keys.describe.return_value = Mock(available=False, lifecycle_version=1, lifecycle='none')
        with patch.object(tde, 'EncryptionKeys', return_value=keys), patch.object(tde, 'generate') as generate:
            with pytest.raises(ValueError, match='no replacement'):
                tde.provision(docker, config, stack, Mock())
            generate.assert_not_called()
        assert snapshot() == before  # Neither caller removes even an empty db directory.
    finally:
        docker.run('volume', 'rm', volume, check=False)


@pytest.mark.parametrize('available,stored,nonempty,creates', [
    (False, False, False, True), (True, False, False, False),
    (True, True, True, False), (False, True, False, False), (False, False, True, False)])
def test_provisioning(available, stored, nonempty, creates):
    """
    GIVEN tde with the supplied available, stored, nonempty, creates cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and generate receives no calls.
    """
    config = configuration()
    config['native_agent'] = True
    config['tde'] = dict(installation_id=str(uuid4()), key_stored=stored)
    identity = config['tde']['installation_id']
    stack = {'services': {'postgres': {'image': 'pinned'}}, 'volumes': {'postgres_data': {'name': 'test-data'}}}
    docker = Mock()
    docker.inspect.return_value = {} if nonempty else None
    docker.run.return_value = '18' if nonempty else ''
    keys = Mock()
    keys.describe.return_value = Mock(available=available, lifecycle_version=1, lifecycle='pending' if available else 'none')
    keys.resolve.return_value = b'new' if creates else b'existing'
    with patch.object(tde, 'EncryptionKeys', return_value=keys), \
         patch.object(tde, 'generate', return_value=b'new') as generate, \
         patch.object(tde, 'publish') as publish:
        if not available and (stored or nonempty):
            with pytest.raises(ValueError, match='no replacement'):
                tde.provision(docker, config, stack, Mock())
            generate.assert_not_called()
            publish.assert_not_called()
        else:
            tde.provision(docker, config, stack, Mock())
            assert generate.called == creates
            assert keys.store_once.called == creates
            publish.assert_called_once_with(config, b'new' if creates else b'existing')
    assert config['tde']['installation_id'] == identity


def test_store_failure_never_publishes_and_retry_reuses_native_key():
    """
    GIVEN the tde case configured with stack.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and save.call_count equals 2.
    """
    config = configuration()
    config['native_agent'] = True
    stack = {'services': {'postgres': {'image': 'pinned'}}, 'volumes': {'postgres_data': {'name': 'test-data'}}}
    keys, docker, save = Mock(), Mock(), Mock()
    keys.describe.return_value = Mock(available=False, lifecycle_version=1, lifecycle='none')
    keys.store_once.side_effect = ValueError('Native unavailable')
    docker.inspect.return_value = None
    with patch.object(tde, 'EncryptionKeys', return_value=keys), \
         patch.object(tde, 'generate', return_value=b'key') as generate, patch.object(tde, 'publish') as publish:
        with pytest.raises(ValueError, match='Native unavailable'):
            tde.provision(docker, config, stack, save)
        identity = config['tde']['installation_id']
        assert save.call_count == 2  # UUID and creation intent are durable before storage.
        publish.assert_not_called()
        # Native may have committed the store even if its response was lost.
        keys.describe.return_value = Mock(available=True, lifecycle_version=1, lifecycle='pending')
        keys.resolve.return_value = b'key'
        tde.provision(docker, config, stack, save)
        assert config['tde']['installation_id'] == identity
        generate.assert_called_once()
        publish.assert_called_once_with(config, b'key')


@pytest.mark.parametrize('filesystem,options,valid', [
    ('tmpfs', 'rw,noswap,nodev', True), ('tmpfs', 'rw,nodev', False), ('ext4', 'rw,noswap', False)])
def test_mount_required(filesystem, options, valid):
    """
    GIVEN tde with the supplied filesystem, options, valid cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    result = Mock(returncode=0, stdout=json.dumps({'filesystems': [{'fstype': filesystem, 'options': options}]}))
    with patch.object(tde.subprocess, 'run', return_value=result):
        if valid:
            tde.verify_mount(Path('/keys'))
        else:
            with pytest.raises(ValueError, match='tmpfs,noswap'):
                tde.verify_mount(Path('/keys'))


def test_render_and_units():
    """
    GIVEN the tde fixtures used by this case.
    WHEN docker_operations.render() runs.
    THEN any() is truthy and any() is false or empty.
    """
    config = configuration()
    stack, _, assets = docker_operations.render(config)
    postgres = stack['services']['postgres']
    assert any(m.get('target') == tde.KEY_DIRECTORY for m in postgres['volumes'])
    assert not any(m.get('target') == 'TDE_KEYRING' for m in postgres['secrets'])
    assert 'TDE_KEYRING' not in stack['secrets']
    assert any(b'pg_tde.enforce_encryption' in value for value in assets.values())
    from scripts.deployment.ingress_service import unit_text
    with patch.object(tde.subprocess, 'run', return_value=Mock(stdout='run-rokorag-test-tde.mount\n')), \
         patch('scripts.deployment.ingress_service.unit_text', side_effect=lambda *args:
               unit_text('/opt/rokorag/python', '/opt/rokorag/server', '/etc/rokorag/settings.json')):
        _, mount, _, loader = tde.units(config, Path('/etc/rokorag/settings.json'))
    assert 'Before=docker.service' in mount
    assert 'RequiredBy=docker.service' in mount
    assert 'Options=noswap,' in mount
    assert 'Requires=run-rokorag-test-tde.mount' in loader
    assert 'Requires=docker.service' not in loader
    assert 'Restart=on-failure' in loader
    assert 'StartLimitIntervalSec=0' in loader


def test_publish_rejects_unverified_mount_and_uses_restricted_atomic_file(tmp_path):
    """
    GIVEN the tde fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN publish rejects unverified mount and uses restricted atomic file.
    """
    with patch.object(tde, 'directory', return_value=tmp_path), \
         patch.object(tde, 'verify_mount', side_effect=ValueError('not noswap')):
        with pytest.raises(ValueError, match='not noswap'):
            tde.publish({}, b'fixture')
        assert list(tmp_path.iterdir()) == []
    with patch.object(tde, 'directory', return_value=tmp_path), patch.object(tde, 'verify_mount'), \
         patch.object(tde.os, 'fchown', create=True) as chown:
        tde.publish({}, b'fixture')
        assert (tmp_path / 'tde.keyring').read_bytes() == b'fixture'
        assert len(list(tmp_path.iterdir())) == 1
        assert chown.call_args.args[1:] == (26, 26)


@pytest.mark.skipif(os.environ.get('RUN_TDE_BACKUP_TEST') != '1', reason='Opt-in Linux systemd validation')
def test_systemd_units_validate(tmp_path):
    """
    GIVEN the tde fixtures used by this case.
    WHEN docker_operations.render() runs.
    THEN result.returncode equals 0 and status.stdout.strip() equals '0'.
    """
    from scripts.deployment.ingress_service import unit_text
    config = configuration()
    image = docker_operations.render(config)[0]['services']['postgres']['image']
    with patch.object(tde.subprocess, 'run', return_value=Mock(stdout='run-rokorag-test-tde.mount\n')), \
         patch('scripts.deployment.ingress_service.unit_text', side_effect=lambda *args:
               unit_text('/bin/true', '/tmp', '/tmp/settings.json')):
        mount_name, mount, loader_name, loader = tde.units(config, Path('/tmp/settings.json'))
    # Generate Linux paths when the test runner is Windows.
    (tmp_path / mount_name).write_bytes(mount.replace('\\', '/').encode())
    (tmp_path / loader_name).write_bytes(loader.encode())
    name = 'rokorag-tde-units-' + uuid4().hex
    try:
        subprocess.run(['docker', 'create', '--name', name, '--network', 'none',
            '--entrypoint', 'systemd-analyze', image, 'verify',
            '/tmp/' + mount_name, '/tmp/' + loader_name], check=True, capture_output=True, timeout=60)
        for filename in (mount_name, loader_name):
            subprocess.run(['docker', 'cp', str(tmp_path / filename), name + ':/tmp/' + filename],
                           check=True, capture_output=True, timeout=60)
        result = subprocess.run(['docker', 'start', '-a', name], capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        status = subprocess.run(['docker', 'inspect', '-f', '{{.State.ExitCode}}', name],
                                capture_output=True, text=True, check=True, timeout=60)
        assert status.stdout.strip() == '0', result.stderr
    finally:
        subprocess.run(['docker', 'rm', '-f', '-v', name], capture_output=True, timeout=60)


# Production startup, migrations and restart are exercised in test_tde_swarm.py.
