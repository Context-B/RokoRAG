"""Backup deployment contracts; included in the normal Python CI/pre-push suite."""
import json
import unittest
import tempfile
import contextlib
import io
import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch

from scripts import test_backups as recovery_runner
from scripts.deployment import backups
from scripts.deployment import docker_operations as swarm
from scripts.deployment.release_artifacts import catalog
from tests.test_swarm_deploy import configuration


class BackupTests(unittest.TestCase):
    def test_recovery_runner_probes_the_selected_docker_engine(self):
        """GIVEN recovery CLI arguments with and without a context override.
        WHEN the runner issues its initial version probe.
        THEN only the explicit context adds a Docker context flag.
        """
        for context in (None, 'backup-test-engine'):
            with self.subTest(context=context):
                args = ['test_backups.py']
                expected = ['docker']
                if context is not None:
                    args += ['--docker-context', context]
                    expected += ['--context', context]
                with (
                    patch.object(sys, 'argv', args),
                    patch.object(swarm.subprocess, 'run', side_effect=RuntimeError('stop after Docker probe')) as run,
                    self.assertRaisesRegex(RuntimeError, 'stop after Docker probe'),
                ):
                    recovery_runner.main()
                self.assertEqual(run.call_args.args[0], expected + ['version', '--format', '{{.Server.Version}}'])
                self.assertEqual(run.call_count, 1)

    def test_databasus_is_not_deployed_for_new_or_legacy_installations(self):
        """
        GIVEN the backups fixtures used by this case.
        WHEN swarm.render() runs.
        THEN databasus is not deployed for new or legacy installations.
        """
        for legacy in (None, 'false', 'true'):
            config = configuration()
            if legacy is not None:
                config['settings']['BACKUPS_ENABLED'] = legacy
            stack, _, _ = swarm.render(config)
            self.assertNotIn('databasus', stack['services'])
            self.assertNotIn('databasus_data', stack['volumes'])
            self.assertIn('summarize_wal=on', stack['services']['postgres']['command'])

    def test_retired_service_is_not_in_rendered_stack(self):
        """
        GIVEN the backups fixtures used by this case.
        WHEN swarm.render() runs.
        THEN retired service is not in rendered stack.
        """
        config = configuration()
        stack, _, _ = swarm.render(config)
        self.assertNotIn('databasus', stack['services'])
        self.assertIn('max_slot_wal_keep_size=10240MB', stack['services']['postgres']['command'])

    def test_wal_limit_validation_and_override(self):
        """
        GIVEN the backups fixtures used by this case.
        WHEN swarm.render() runs.
        THEN 'max_slot_wal_keep_size=20480MB' appears in the expected value and
          swarm.DeploymentError is raised.
        """
        config = configuration()
        config['settings'].update(BACKUPS_WAL_LIMIT_MB='20480')
        self.assertIn('max_slot_wal_keep_size=20480MB', swarm.render(config)[0]['services']['postgres']['command'])
        for value in ('0', '-1', '1GB', '1;bad', '10000000'):
            config['settings']['BACKUPS_WAL_LIMIT_MB'] = value
            with self.assertRaises(swarm.DeploymentError):
                swarm.render(config)

    def test_prepare_restricts_replication_to_selected_network_and_uses_stdin(self):
        """
        GIVEN the backups case configured with docker and password.
        WHEN all() runs.
        THEN prepare restricts replication to selected network and uses stdin.
        """
        docker = Mock()
        docker.run.side_effect = ['task123\n', json.dumps([{'IPAM': {'Config': [{'Subnet': '10.0.2.0/24'}]}}]),
                                  '', '/var/lib/postgresql/18/docker/pg_hba.conf\n', '', 't']
        password = "long-password-with-'quote"
        backups.prepare(docker, configuration(), password)
        calls = docker.run.call_args_list
        self.assertTrue(all(password not in str(call.args) for call in calls))
        self.assertIn("''quote", calls[2].kwargs['input'])
        self.assertEqual(calls[4].kwargs['input'], 'host replication rokorag_backup 10.0.2.0/24 scram-sha-256\n')
        self.assertIn('NOSUPERUSER', calls[2].kwargs['input'])
        self.assertIn('pg_switch_wal()', calls[2].kwargs['input'])

    def test_missing_or_ambiguous_tasks_fail_before_provisioning(self):
        """
        GIVEN the backups fixtures used by this case.
        WHEN backups.prepare() runs.
        THEN swarm.DeploymentError is raised and docker.run.call_count equals 1.
        """
        for result in ('', 'task1\ntask2\n'):
            docker = Mock()
            docker.run.return_value = result
            with self.assertRaises(swarm.DeploymentError):
                backups.prepare(docker, configuration(), 'a' * 24)
            self.assertEqual(docker.run.call_count, 1)

    def test_invalid_password_does_not_touch_docker(self):
        """
        GIVEN the backups case configured with docker.
        WHEN backups.prepare() runs.
        THEN invalid password does not touch docker.
        """
        docker = Mock()
        for password in ('short', 'a' * 24 + '\n'):
            with self.assertRaises(ValueError):
                backups.prepare(docker, configuration(), password)
        docker.run.assert_not_called()

    def test_readiness_requires_setup_and_recent_passing_drill(self):
        """
        GIVEN the backups fixtures used by this case.
        WHEN backups.report_readiness() runs.
        THEN readiness requires setup and recent passing drill.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'readiness.json'
            evidence = Path(directory) / 'evidence.json'
            now = datetime.now(timezone.utc).isoformat()
            with patch.object(backups, 'readiness_path', return_value=path), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertFalse(backups.report_readiness(Path('settings.json')))
                self.assertIn('INSTALLATION INCOMPLETE', output.getvalue())
                evidence.write_text(json.dumps(dict(verified_at=now, storage='s3', scheduled=True,
                    wal_streaming=True, encrypted=True, key_recovery_verified=True,
                    notification_test_passed=True, backup_reference='backup-1', password='must-not-persist')))
                backups.record_evidence(Path('settings.json'), 'record-setup', evidence)
                self.assertNotIn('must-not-persist', path.read_text())
                self.assertFalse(backups.report_readiness(Path('settings.json')))
                evidence.write_text(json.dumps(dict(verified_at=now, data_loss_seconds=301,
                    restore_seconds=3600, application_checks_passed=True, backup_reference='backup-1')))
                with self.assertRaises(ValueError):
                    backups.record_evidence(Path('settings.json'), 'record-drill', evidence)
                report = json.loads(evidence.read_text())
                report['data_loss_seconds'] = 120
                evidence.write_text(json.dumps(report))
                backups.record_evidence(Path('settings.json'), 'record-drill', evidence)
                # Legacy operator evidence must never establish live protection.
                self.assertFalse(backups.report_readiness(Path('settings.json')))
                document = json.loads(path.read_text())
                document['drill']['verified_at'] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
                path.write_text(json.dumps(document))
                self.assertFalse(backups.report_readiness(Path('settings.json')))
                # Reconfiguring storage requires a fresh drill.
                report = document['setup']
                evidence.write_text(json.dumps(report))
                backups.record_evidence(Path('settings.json'), 'record-setup', evidence)
                self.assertNotIn('drill', json.loads(path.read_text()))

    def test_invalid_or_missing_verification_does_not_create_readiness(self):
        """
        GIVEN the backups fixtures used by this case.
        WHEN datetime.now(timezone.utc).isoformat() runs.
        THEN invalid or missing verification does not create readiness.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'readiness.json'
            evidence = Path(directory) / 'evidence.json'
            with patch.object(backups, 'readiness_path', return_value=path):
                for report in ({}, {'verified_at': '2099-01-01T00:00:00+00:00'},
                               {'verified_at': datetime.now(timezone.utc).isoformat(), 'storage': 'local'}):
                    evidence.write_text(json.dumps(report))
                    with self.assertRaises(ValueError):
                        backups.record_evidence(Path('settings.json'), 'record-setup', evidence)
                self.assertFalse(path.exists())

    def test_healthy_service_without_evidence_is_not_backup_ready(self):
        """
        GIVEN the backups case configured with docker.
        WHEN backups.main() runs.
        THEN healthy service without evidence is not backup ready.
        """
        config = configuration()
        config['settings']['BACKUPS_ENABLED'] = 'false'
        docker = Mock()
        docker.run.side_effect = ['task123', 'healthcheck ok']
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(swarm, 'load_configuration', return_value=config), \
                patch.object(swarm, 'verify_installation_engine'), \
                patch.object(swarm, 'Docker', return_value=docker), \
                patch.object(backups, 'readiness_path', return_value=Path(directory) / 'missing.json'), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(backups.main(['status', '--config', 'settings.json']), 2)
            self.assertIn('Databasus is serving', output.getvalue())
            self.assertIn('INSTALLATION INCOMPLETE', output.getvalue())

    def test_corrupt_record_is_not_ready(self):
        """
        GIVEN the backups fixtures used by this case.
        WHEN backups.report_readiness() runs.
        THEN corrupt record is not ready.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'readiness.json'
            with patch.object(backups, 'readiness_path', return_value=path), contextlib.redirect_stdout(io.StringIO()):
                for value in ('not json', '{"version": 1, "setup": true}', '{"version": 1, "setup": {}}'):
                    path.write_text(value)
                    self.assertFalse(backups.report_readiness(Path('settings.json')))
