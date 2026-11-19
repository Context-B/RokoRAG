import json
from unittest.mock import Mock, patch

import pytest

from scripts.deployment import lifecycle_state as lifecycle
from scripts.deployment.docker_operations import DeploymentError
from scripts.setup.lifecycle_launchers import write_launchers


def test_stop_retry_preserves_counts_and_start_restores_disabled_service(tmp_path):
    """
    GIVEN the lifecycle state case configured with state and docker.
    WHEN lifecycle.restore() runs.
    THEN stop retry preserves counts and start restores disabled service.
    """
    settings = tmp_path / 'settings.json'
    state = tmp_path / 'state.json'
    docker = Mock()
    docker.run.return_value = json.dumps({'ID': 'engine'})
    config = {'stack': 'rokorag'}
    services = {f'rokorag_{name}': {'ID': name, 'Spec': {'Mode': {'Replicated': {'Replicas': count}}}}
                for name, count in [('console', 1), ('worker', 4), ('disabled', 0)]}
    with patch.object(lifecycle.ops, 'state_path', return_value=state):
        lifecycle.remember(settings, docker, config, services)
        for service in services.values():
            service['Spec']['Mode']['Replicated']['Replicas'] = 0
        lifecycle.remember(settings, docker, config, services)
        assert lifecycle.restore(settings, docker, config, services) == ['rokorag_console', 'rokorag_worker']
    docker.run.assert_called_with('service', 'scale', '--detach=true',
                                  'rokorag_console=1', 'rokorag_disabled=0', 'rokorag_worker=4')


def test_start_rejects_replaced_service_before_scaling(tmp_path):
    """
    GIVEN the lifecycle state case configured with docker and record.
    WHEN pytest.raises() runs.
    THEN start rejects replaced service before scaling.
    """
    docker = Mock()
    docker.run.return_value = json.dumps({'ID': 'engine'})
    record = tmp_path / 'state.stopped.json'
    record.write_text(json.dumps({'engine_id': 'engine', 'stack': 'rokorag',
                                 'services': {'rokorag_console': {'id': 'old', 'replicas': 1}}}))
    with patch.object(lifecycle, 'path', return_value=record):
        with pytest.raises(DeploymentError, match='replaced'):
            lifecycle.restore(tmp_path / 'settings.json', docker, {'stack': 'rokorag'}, {'rokorag_console': {'ID': 'new'}})
    assert not any(call.args[:2] == ('service', 'scale') for call in docker.run.call_args_list)


def test_launchers_use_permanent_runtime_without_setup(tmp_path):
    """
    GIVEN the lifecycle state fixtures used by this case.
    WHEN (tmp_path / f'{action}.ps1').exists() runs.
    THEN (tmp_path / f'{action}.ps1').exists() is truthy and b'/r' is absent from
      (tmp_path / f'{action}.sh').read_bytes().
    """
    write_launchers(tmp_path)
    for action in ('start', 'stop', 'restart', 'reset'):
        assert (tmp_path / f'{action}.ps1').exists()
        assert b'\r' not in (tmp_path / f'{action}.sh').read_bytes()
    write_launchers(tmp_path, '/opt/rokorag/runtime-example')
    text = (tmp_path / 'start.sh').read_text()
    assert 'root=/opt/rokorag/runtime-example' in text
    assert 'setup.sh' not in text
