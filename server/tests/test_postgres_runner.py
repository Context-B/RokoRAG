"""Lifecycle and selection checks without Docker or external databases."""
import json
import subprocess
from unittest.mock import Mock, patch

import pytest

from scripts.test_postgres import DATABASES, MODULES, Runner, check_selection, image_reference, report_counts


def test_registry_requires_every_marked_module():
    """
    GIVEN the PostgreSQL runner case configured with collection.
    WHEN check_selection() runs.
    THEN registry requires every marked module.
    """
    collection = '\n'.join(path + '::test_example' for path in MODULES)
    assert check_selection(collection) == len(MODULES)
    for bad in ('', collection + '\ntests/test_unregistered.py::test_new',
                '\n'.join(collection.splitlines()[1:])):
        with pytest.raises(RuntimeError, match='registry mismatch'):
            check_selection(bad)


def test_image_is_deployment_digest():
    """
    GIVEN the PostgreSQL runner fixtures used by this case.
    WHEN image_reference() runs.
    THEN image is deployment digest.
    """
    assert image_reference().startswith('percona/percona-distribution-postgresql:')
    assert '@sha256:' in image_reference()


@pytest.mark.parametrize('error', [RuntimeError('Docker unavailable'), TimeoutError('readiness timeout'),
    subprocess.TimeoutExpired('pytest', 180), KeyboardInterrupt()])
def test_failure_and_interruption_always_cleanup_and_report(tmp_path, error):
    """
    GIVEN PostgreSQL runner with the supplied error cases.
    WHEN runner.run() runs.
    THEN runner.run() equals 1 and cleanup receives the expected call.
    """
    runner = Runner(tmp_path)
    with patch.object(runner, 'provision', side_effect=error), patch.object(runner, 'cleanup') as cleanup:
        assert runner.run() == 1
    cleanup.assert_called_once()
    assert json.loads((tmp_path/'summary.json').read_text())['exit_code'] == 1


def test_provision_rejects_unavailable_docker(tmp_path):
    """
    GIVEN the PostgreSQL runner case configured with runner.
    WHEN pytest.raises() runs.
    THEN provision rejects unavailable docker.
    """
    runner = Runner(tmp_path)
    with patch.object(runner, 'command', return_value=Mock(returncode=1, stdout='offline')) as command:
        with pytest.raises(RuntimeError, match='Docker engine unavailable'):
            runner.provision()
    assert command.call_count == 1
    assert not runner.created


def test_cleanup_removes_only_owned_container_even_if_logs_fail(tmp_path):
    """
    GIVEN the PostgreSQL runner case configured with runner.
    WHEN pytest.raises() runs.
    THEN cleanup removes only owned container even if logs fail.
    """
    runner = Runner(tmp_path)
    runner.created = True
    with patch.object(runner, 'command', side_effect=[RuntimeError('logs failed'), Mock(returncode=0)]) as command:
        with pytest.raises(RuntimeError, match='logs failed'):
            runner.cleanup()
    assert command.call_args.args[0] == ['docker', 'rm', '-f', '-v', runner.name]
    assert command.call_args.kwargs['cleanup'] is True


def test_cleanup_failure_is_reported(tmp_path):
    """
    GIVEN the PostgreSQL runner case configured with runner.
    WHEN runner.run() runs.
    THEN cleanup failure is reported.
    """
    runner = Runner(tmp_path)
    with patch.object(runner, 'provision', side_effect=RuntimeError('startup')), \
         patch.object(runner, 'cleanup', side_effect=RuntimeError('remove failed')):
        assert runner.run() == 1
    assert json.loads((tmp_path/'summary.json').read_text())['cleanup_error'] == 'remove failed'


def test_process_environment_and_reports_do_not_expose_parent_database(tmp_path, monkeypatch):
    """
    GIVEN the PostgreSQL runner case configured with runner.
    WHEN all() runs.
    THEN process environment and reports do not expose parent database.
    """
    monkeypatch.setenv('PIPELINE_TEST_DATABASE_URL', 'production-must-not-be-used')
    runner = Runner(tmp_path)
    assert all(key not in runner.env for key in DATABASES)
    runner.save('diagnostic.log', runner.password)
    assert (tmp_path/'diagnostic.log').read_text() == '[redacted]'
    import os
    assert os.environ['PIPELINE_TEST_DATABASE_URL'] == 'production-must-not-be-used'


def test_deadline_prevents_new_commands(tmp_path):
    """
    GIVEN the PostgreSQL runner case configured with runner.
    WHEN pytest.raises() runs.
    THEN deadline prevents new commands.
    """
    runner = Runner(tmp_path, deadline_seconds=-1)
    with pytest.raises(TimeoutError), patch('subprocess.run') as run:
        runner.command(['docker', 'version'])
    run.assert_not_called()


def test_failed_module_does_not_stop_remaining_modules(tmp_path):
    """
    GIVEN the PostgreSQL runner case configured with runner.
    WHEN runner.run() runs.
    THEN failed module does not stop remaining modules.
    """
    runner = Runner(tmp_path)
    def command(args, **kwargs):
        if '--collect-only' in args:
            return Mock(returncode=0, stdout='\n'.join(p+'::test_example' for p in MODULES))
        module = args[3]
        failed = module == MODULES[0]
        path = next(a.split('=', 1)[1] for a in args if a.startswith('--junitxml='))
        from pathlib import Path
        Path(path).write_text('<testsuites><testsuite><testcase>' +
                             ('<failure/>' if failed else '') + '</testcase></testsuite></testsuites>')
        return Mock(returncode=int(failed), stdout='test output')
    with patch.object(runner, 'provision'), patch.object(runner, 'reset_databases') as reset, \
         patch.object(runner, 'command', side_effect=command), patch.object(runner, 'cleanup'):
        assert runner.run() == 1
    assert reset.call_count == len(MODULES)
    assert len(json.loads((tmp_path/'summary.json').read_text())['modules']) == len(MODULES)


def test_report_counts_errors_and_skips(tmp_path):
    """
    GIVEN the PostgreSQL runner case configured with report.
    WHEN report_counts() runs.
    THEN report counts errors and skips.
    """
    report = tmp_path/'report.xml'
    report.write_text('<testsuites><testsuite><testcase><error/></testcase>'
                      '<testcase><skipped/></testcase></testsuite></testsuites>')
    assert report_counts(report) == {'tests': 2, 'failures': 1, 'skipped': 1}



def test_readiness_timeout_is_bounded(tmp_path):
    """
    GIVEN the PostgreSQL runner case configured with runner.
    WHEN pytest.raises() runs.
    THEN readiness timeout is bounded.
    """
    import psycopg
    runner = Runner(tmp_path)
    with patch.object(runner, 'command', side_effect=[Mock(returncode=0), Mock(returncode=0),
         Mock(returncode=0, stdout='127.0.0.1:12345\n')]), \
         patch('scripts.test_postgres.time.monotonic', side_effect=[0, 0, 91]), \
         patch('scripts.test_postgres.time.sleep'), \
         patch('scripts.test_postgres.psycopg.connect', side_effect=psycopg.OperationalError('not ready')):
        with pytest.raises(TimeoutError, match='readiness'):
            runner.provision()
    assert runner.created


def test_command_uses_bounded_subprocess_timeout(tmp_path):
    """
    GIVEN the PostgreSQL runner case configured with runner.
    WHEN pytest.raises() runs.
    THEN command uses bounded subprocess timeout.
    """
    runner = Runner(tmp_path)
    with patch('scripts.test_postgres.subprocess.run', side_effect=subprocess.TimeoutExpired('docker', 1)) as run:
        with pytest.raises(subprocess.TimeoutExpired):
            runner.command(['docker', 'version'], timeout=1)
    assert run.call_args.kwargs['timeout'] == 1
