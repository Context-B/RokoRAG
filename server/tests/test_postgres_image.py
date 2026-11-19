"""Deployment contract and opt-in fresh Percona image acceptance test."""
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest
import yaml

from scripts.deployment import docker_operations as operations
from scripts.deployment.release_artifacts import catalog
from tests.test_swarm_deploy import configuration

ROOT = Path(__file__).resolve().parents[1]


def test_percona_deployment_contract():
    """
    GIVEN the PostgreSQL image fixtures used by this case.
    WHEN operations.render() runs.
    THEN service['image'].startswith() is truthy and compose['image'] equals
      service['image'].
    """
    service = operations.render(configuration())[0]['services']['postgres']
    compose = yaml.safe_load((ROOT / 'deployment/docker-compose.yml').read_text())['services']['postgres']
    assert service['image'].startswith('percona/percona-distribution-postgresql:18.6@sha256:')
    assert compose['image'] == service['image']
    assert catalog(ROOT)['postgres']['default']['upstream'] == service['image']
    for definition in (service, compose):
        assert definition['user'] == '0'
        assert definition['environment']['PGDATA'] == '/var/lib/postgresql/18/docker'
        assert definition['environment']['POSTGRES_HOST_AUTH_METHOD'] == 'scram-sha-256'
        assert definition['environment']['POSTGRES_INITDB_ARGS'] == '--encoding=UTF8'
    assert service['environment']['POSTGRES_PASSWORD_FILE'] == '/run/secrets/POSTGRES_PASSWORD'
    assert 'summarize_wal=on' in service['command']
    assert 'shared_preload_libraries=pg_tde' in service['command']
    assert service['entrypoint'] == ['/bin/bash', '/run/configs/postgres-start.sh']
    assert 'databasus' not in operations.render(configuration())[0]['services']


@pytest.mark.skipif(os.environ.get('RUN_POSTGRES_IMAGE_TEST') != '1',
                    reason='Set RUN_POSTGRES_IMAGE_TEST=1 for isolated Docker image acceptance')
def test_fresh_percona_extensions_and_restart():
    """
    GIVEN the PostgreSQL image fixtures used by this case.
    WHEN operations.render() runs.
    THEN sql(query).splitlines()[-1] equals '1' and sql() equals 'heap'.
    """
    service = operations.render(configuration())[0]['services']['postgres']
    name = 'rokorag-percona-test-' + uuid4().hex
    volume = name + '-data'

    def docker(*args, check=True):
        return subprocess.run(['docker', *args], text=True, capture_output=True,
                              check=check, timeout=180).stdout.strip()

    def sql(query):
        return docker('exec', '--user', 'postgres', name, 'psql', '-XAt',
                      '-v', 'ON_ERROR_STOP=1', '-U', 'rokorag', '-d', 'rokorag', '-c', query)

    def ready():
        for _ in range(60):
            try:
                if sql('SELECT 1') == '1':
                    return
            except subprocess.CalledProcessError:
                pass
            time.sleep(1)
        raise AssertionError('PostgreSQL startup failed: ' + docker('logs', name))

    try:
        docker('volume', 'create', volume)
        # Public fixture password; exercise the same password-file interface as Swarm.
        docker('run', '-d', '--name', name, '--network', 'none', '--user', '0',
               '--mount', f'type=volume,source={volume},target=/var/lib/postgresql',
               '--tmpfs', '/run/secrets', '-e', 'PGDATA=' + service['environment']['PGDATA'],
               '-e', 'POSTGRES_USER=rokorag', '-e', 'POSTGRES_DB=rokorag',
               '-e', 'POSTGRES_HOST_AUTH_METHOD=scram-sha-256',
               '-e', 'POSTGRES_INITDB_ARGS=' + service['environment']['POSTGRES_INITDB_ARGS'],
               '-e', 'POSTGRES_PASSWORD_FILE=/run/secrets/POSTGRES_PASSWORD',
               '--entrypoint', '/bin/bash', service['image'], '-c',
               "printf fixture-password > /run/secrets/POSTGRES_PASSWORD; "
               'chmod 644 /run/secrets/POSTGRES_PASSWORD; exec /entrypoint.sh "$@"',
               'test', *service['command'], '-c', 'shared_preload_libraries=pg_tde')
        ready()
        sql('CREATE EXTENSION vector; CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; '
            'CREATE EXTENSION pg_tde; '
            'CREATE TABLE image_test (id integer PRIMARY KEY, embedding vector(3)); '
            "INSERT INTO image_test VALUES (1, '[1,0,0]'), (2, '[0,1,0]'); "
            'CREATE INDEX ON image_test USING hnsw (embedding vector_l2_ops);')
        query = "SET enable_seqscan=off; SELECT id FROM image_test ORDER BY embedding <-> '[1,0,0]' LIMIT 1"
        assert sql(query).splitlines()[-1] == '1'
        assert sql('SHOW default_table_access_method') == 'heap'
        assert sql("SELECT count(*) FROM pg_hba_file_rules WHERE auth_method='scram-sha-256'") != '0'
        assert docker('exec', name, 'bash', '-c', 'ps -o user= -p 1') == 'postgres'
        print(sql('SELECT version()'))
        print(sql("SELECT extname, extversion FROM pg_extension ORDER BY extname"))
        docker('restart', name)
        ready()
        assert sql('SELECT count(*) FROM image_test') == '2'
        assert sql(query).splitlines()[-1] == '1'
    finally:
        docker('rm', '-f', '-v', name, check=False)
        docker('volume', 'rm', volume, check=False)
