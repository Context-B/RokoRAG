import json
from unittest.mock import Mock
import pytest
from scripts import restore_backup as recovery


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    config = dict(stack='test', settings={}, tde={'installation_id': 'original'})
    replicas = {'test_postgres': 1, 'test_console': 1, 'test_one-time-db-migrate': 1}
    record = dict(state='failed', volume='test_postgres_data', image='image', installation_id='original',
                  container='test_restore_verify_' + 'a' * 32, replicas=replicas)
    path = tmp_path / 'restore.json'; path.write_text(json.dumps(record))
    docker = Mock()
    def inspect(kind, name):
        if kind == 'volume': return {'CreatedAt': 'original-date'}
        if name == 'postgres': return {'Mounts': [{'Name': record['volume'], 'Destination': '/var/lib/postgresql'}]}
        return None
    docker.inspect.side_effect = inspect
    docker.run.side_effect = lambda *args, **kw: 'postgres' if args[0] == 'ps' else 't' if args[-1] == 'SELECT NOT pg_is_in_recovery()' else ''
    monkeypatch.setattr(recovery.ops, 'load_configuration', lambda path: config)
    monkeypatch.setattr(recovery.ops, 'Docker', lambda config: docker)
    monkeypatch.setattr(recovery.ops, 'verify_installation_engine', Mock())
    monkeypatch.setattr(recovery.ops, 'render', lambda config: ({'services': {'postgres': {'image': 'image'}},
        'volumes': {'postgres_data': {'name': 'test_postgres_data'}}},))
    monkeypatch.setattr(recovery, 'installation_directory', lambda stack: tmp_path)
    monkeypatch.setattr(recovery, 'service_replicas', lambda *args: replicas)
    monkeypatch.setattr(recovery, 'wait_stopped', Mock())
    monkeypatch.setattr(recovery, 'EncryptionKeys', Mock(return_value=Mock(resolve=Mock(return_value=b'key'))))
    monkeypatch.setattr(recovery.tde, 'install_mount', Mock())
    monkeypatch.setattr(recovery.tde, 'publish', Mock())
    monkeypatch.setattr(recovery.tde, 'verify_database', Mock())
    wait = Mock(); monkeypatch.setattr(recovery.ops, 'wait_services', wait)
    return config, docker, path, record, wait


def test_old_record_rechecks_without_overwrite_and_ignores_jobs(fixture):
    """
    GIVEN the restore recheck fixtures used by this case.
    WHEN path.read_text() runs.
    THEN json.loads(path.read_text())['state'] equals 'completed' and all() is truthy.
    """
    config, docker, path, record, wait = fixture
    recovery.recheck('settings', yes=True)
    assert json.loads(path.read_text())['state'] == 'completed'
    assert all('test_one-time-db-migrate' not in call.args[1] for call in wait.call_args_list)
    assert all(call.args[0] not in {'cp', 'run', 'create', 'volume'} for call in docker.run.call_args_list)
    scales = [call.args for call in docker.run.call_args_list if call.args[:2] == ('service', 'scale')]
    assert not any('test_one-time-db-migrate=1' in args for args in scales)


@pytest.mark.parametrize('database_failure', [True, False])
def test_failed_checks_record_phase_and_stop_services(fixture, database_failure):
    """
    GIVEN restore recheck with the supplied database failure cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and saved['state'] equals 'failed'.
    """
    config, docker, path, record, wait = fixture
    wait.side_effect = [ValueError('database unavailable')] if database_failure else [None, ValueError('console unavailable')]
    with pytest.raises(ValueError, match='Recheck failed'):
        recovery.recheck('settings', yes=True)
    saved = json.loads(path.read_text())
    assert saved['state'] == 'failed'
    assert saved['phase'] == ('database verification' if database_failure else 'service restart')
    assert 'unavailable' in saved['error']
    assert 'test_console=0' in docker.run.call_args.args


@pytest.mark.parametrize('field,value', [('installation_id', 'other'), ('image', 'other'), ('volume', 'other')])
def test_mismatched_record_refused_before_changes(fixture, field, value):
    """
    GIVEN restore recheck with the supplied field, value cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and docker.run receives no calls.
    """
    config, docker, path, record, wait = fixture
    record[field] = value; path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match='does not match'):
        recovery.recheck('settings', yes=True)
    docker.run.assert_not_called()


def test_running_verifier_refused(fixture):
    """
    GIVEN the restore recheck fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and docker.run receives no calls.
    """
    config, docker, path, record, wait = fixture
    docker.inspect.side_effect = lambda kind, name: {'CreatedAt': 'date'} if kind == 'volume' else {'State': {'Running': True}}
    with pytest.raises(ValueError, match='Verifier is running'):
        recovery.recheck('settings', yes=True)
    docker.run.assert_not_called()


def test_stopped_verifier_removed_only_after_matching_volume(fixture):
    """
    GIVEN the restore recheck case configured with original.
    WHEN recovery.recheck() runs.
    THEN docker.run receives the expected call and json.loads(path.read_text())['state']
      equals 'completed'.
    """
    config, docker, path, record, wait = fixture
    original = docker.inspect.side_effect
    def inspect(kind, name):
        if name == record['container']:
            return {'State': {'Running': False}, 'Config': {'Image': record['image']},
                    'Mounts': [{'Name': record['volume'], 'Destination': '/var/lib/postgresql'}]}
        return original(kind, name)
    docker.inspect.side_effect = inspect
    recovery.recheck('settings', yes=True)
    docker.run.assert_any_call('rm', '-v', record['container'])
    assert json.loads(path.read_text())['state'] == 'completed'
