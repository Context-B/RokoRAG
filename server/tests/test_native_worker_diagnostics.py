import socket
import unittest

from app.workers.native_configuration_worker import log_sync_failure, SYNC_ERRORS
from shared.native_enrollment import connection_error, EnrollmentError


def test_dependency_failure_preserves_liveness_but_not_readiness(tmp_path, monkeypatch):
    """
    GIVEN the native worker diagnostics case configured with stopped.
    WHEN worker.main() runs.
    THEN dependency failure preserves liveness but not readiness.
    """
    from unittest.mock import Mock
    from app.workers import native_configuration_worker as worker
    for name in ('HEALTH', 'READY', 'FAILURE'):
        monkeypatch.setattr(worker, name, tmp_path / name)
    worker.READY.touch()
    monkeypatch.setenv('ROKORAG_NATIVE_CHAT_CONFIGURATION', '{}')
    monkeypatch.setattr(worker.sys, 'argv', ['worker'])
    monkeypatch.setattr(worker.signal, 'signal', Mock())
    stopped = Mock()
    stopped.is_set.side_effect = [False, True]
    monkeypatch.setattr(worker.threading, 'Event', lambda: stopped)
    recovery = Mock()
    recovery.synchronize.side_effect = EnrollmentError('NATIVE_RECOVERY_HTTP_503')
    monkeypatch.setattr(worker, 'NativeRecovery', lambda *a, **k: recovery)
    monkeypatch.setattr(worker, 'GatewayClient', Mock())
    assert worker.main() == 0
    assert worker.HEALTH.exists()
    assert not worker.READY.exists()
    assert 'NATIVE_RECOVERY_HTTP_503' in worker.FAILURE.read_text()


class NativeWorkerDiagnosticsTests(unittest.TestCase):
    def test_dns_failure_names_endpoint_and_container_resolution(self):
        """
        GIVEN the native worker diagnostics case configured with error.
        WHEN log_sync_failure() runs.
        THEN expected appears in output and 'private diagnostic' is absent from output.
        """
        error = connection_error('https://examplehost:7446', socket.gaierror(-2, 'private diagnostic'))
        with self.assertLogs(level='WARNING') as captured:
            log_sync_failure(error)
        output = '\n'.join(captured.output)
        for expected in ('in this container', 'https://examplehost:7446', "Host not found: 'examplehost'",
                         '/etc/hosts', 'retrying in 30 seconds'):
            self.assertIn(expected, output)
        self.assertNotIn('private diagnostic', output)

    def test_unknown_error_does_not_leak_message(self):
        """
        GIVEN the native worker diagnostics fixtures used by this case.
        WHEN log_sync_failure() runs.
        THEN unknown error does not leak message.
        """
        with self.assertLogs(level='WARNING') as captured:
            log_sync_failure(ValueError('password=secret'))
        output = '\n'.join(captured.output)
        self.assertIn('ValueError', output)
        self.assertNotIn('password', output)

    def test_reviewed_sync_errors_are_actionable(self):
        """
        GIVEN the native worker diagnostics fixtures used by this case.
        WHEN log_sync_failure() runs.
        THEN reviewed sync errors are actionable.
        """
        for message in (*SYNC_ERRORS, 'NATIVE_RECOVERY_HTTP_403',
                        'ROOT_CONFIGURATION_HTTP_500', 'CHAT_CONFIGURATION_HTTP_409'):
            with self.subTest(message=message), self.assertLogs(level='WARNING') as captured:
                log_sync_failure(EnrollmentError(message))
            self.assertIn(message.split(':', 1)[0], '\n'.join(captured.output))

    def test_unknown_enrollment_error_keeps_location_without_sensitive_text(self):
        """
        GIVEN the native worker diagnostics fixtures used by this case.
        WHEN log_sync_failure() runs.
        THEN unknown enrollment error keeps location without sensitive text.
        """
        try:
            raise EnrollmentError('CHAT_CONFIGURATION_HTTP_403 password=secret')
        except EnrollmentError as error:
            with self.assertLogs(level='WARNING') as captured:
                log_sync_failure(error)
        output = '\n'.join(captured.output)
        self.assertIn('test_native_worker_diagnostics.py:', output)
        self.assertIn('EnrollmentError', output)
        self.assertNotIn('password', output)
        self.assertNotIn('secret', output)
