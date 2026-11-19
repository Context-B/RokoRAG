import io
import tarfile
from unittest.mock import Mock

import pytest

from scripts.restore_backup import validate_archive, require_offline
from scripts.deployment import docker_operations as ops
from tests.test_swarm_deploy import configuration


def archive(path, extra=None):
    with tarfile.open(path, 'w') as output:
        for name, data in {'PG_VERSION': b'18\n', 'global/pg_control': b'control',
                           'backup_manifest': b'{}', 'pg_tde/wal_keys': b'keys'}.items():
            member = tarfile.TarInfo(name); member.size = len(data)
            output.addfile(member, io.BytesIO(data))
        if extra:
            output.addfile(extra)


def test_physical_archive_compatibility_and_budget(tmp_path):
    """
    GIVEN the restore backup case configured with path.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    path = tmp_path / 'database.tar'; archive(path)
    validate_archive(path, '18', 1024)
    with pytest.raises(ValueError, match='version'):
        validate_archive(path, '17', 1024)
    with pytest.raises(ValueError, match='capacity'):
        validate_archive(path, '18', 1)


@pytest.mark.parametrize('name,kind', [('../outside', tarfile.REGTYPE),
    ('PG_VERSION', tarfile.REGTYPE), ('link', tarfile.SYMTYPE), ('device', tarfile.CHRTYPE)])
def test_unsafe_database_archives_rejected(tmp_path, name, kind):
    """
    GIVEN restore backup with the supplied name, kind cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    path = tmp_path / 'database.tar'
    member = tarfile.TarInfo(name); member.type = kind; member.linkname = '/etc/passwd'
    archive(path, member)
    with pytest.raises(ValueError, match='Unsafe'):
        validate_archive(path, '18', 1024)


def test_running_stack_blocks_recovery():
    """
    GIVEN the restore backup case configured with docker.
    WHEN pytest.raises() runs.
    THEN running stack blocks recovery.
    """
    docker = Mock(); docker.run.return_value = 'service-id'
    with pytest.raises(ValueError, match='Stop/remove'):
        require_offline(docker, {'stack': 'fixture'})


def test_replica_counts_preserved_and_global_services_rejected():
    """
    GIVEN the restore backup case configured with docker and services.
    WHEN service_replicas() runs.
    THEN replica counts preserved and global services rejected.
    """
    import json
    from scripts.restore_backup import service_replicas, scale
    docker = Mock()
    services = [{'Spec': {'Name': 'fixture_postgres', 'Mode': {'Replicated': {'Replicas': 1}}}},
                {'Spec': {'Name': 'fixture_worker', 'Mode': {'Replicated': {'Replicas': 4}}}},
                {'Spec': {'Name': 'fixture_job', 'Mode': {'Replicated': {'Replicas': 0}}}}]
    docker.run.side_effect = ['ids', json.dumps(services)]
    replicas = service_replicas(docker, {'stack': 'fixture'})
    assert replicas == {'fixture_postgres': 1, 'fixture_worker': 4, 'fixture_job': 0}
    docker.run.side_effect = None
    scale(docker, replicas)
    docker.run.assert_called_with('service', 'scale', '--detach',
        'fixture_postgres=1', 'fixture_worker=4', 'fixture_job=0')
    services[0]['Spec']['Mode'] = {'Global': {}}
    docker.run.side_effect = ['ids', json.dumps(services)]
    with pytest.raises(ValueError, match='global'):
        service_replicas(docker, {'stack': 'fixture'})


def test_running_volume_consumer_prevents_replacement(monkeypatch):
    """
    GIVEN the restore backup case configured with docker.
    WHEN pytest.raises() runs.
    THEN running volume consumer prevents replacement.
    """
    import scripts.restore_backup as recovery
    docker = Mock()
    docker.run.side_effect = lambda *args: 'container' if args[-1] == 'volume=database' else ''
    monkeypatch.setattr(recovery.time, 'sleep', lambda seconds: None)
    with pytest.raises(ValueError, match='replacement was not started'):
        recovery.wait_stopped(docker, {'stack': 'fixture'}, 'database')
    assert all(call.args[0] == 'ps' for call in docker.run.call_args_list)



