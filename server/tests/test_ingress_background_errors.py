"""Background failures remain diagnosable after the HTTP request returns."""
from io import BytesIO
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.deployment import ingress_service


@pytest.mark.parametrize('saved_failure', [False, True])
def test_background_failure_logs_exception_and_preserves_saved_status(monkeypatch, caplog, saved_failure):
    """
    GIVEN ingress background errors with the supplied saved failure cases.
    WHEN handler.do_POST() runs.
    THEN background failure logs exception and preserves saved status.
    """
    failure = RuntimeError('Unexpected deployment failure')
    job = {'state': 'running'}

    def save(name, value):
        job.clear()
        job.update(value)

    def operation(action, payload):
        if saved_failure:
            save('job', {'state': 'failed', 'message': 'Rollback also failed.'})
        raise failure

    manager = SimpleNamespace(save=save, operation=operation, document=lambda *args: dict(job))
    handler = object.__new__(ingress_service.Handler)
    handler.server = SimpleNamespace(manager=manager, busy=Lock())
    handler.path = '/login-origin'
    handler.headers = {'Content-Length': '2'}
    handler.rfile = BytesIO(b'{}')
    handler.wfile = BytesIO()
    handler.send_response = Mock()
    handler.send_header = Mock()
    handler.end_headers = Mock()
    monkeypatch.setattr(ingress_service.threading, 'Thread',
                        lambda *, target, daemon: SimpleNamespace(start=target))

    handler.do_POST()

    handler.send_response.assert_called_once_with(202)
    assert job['state'] == 'failed'
    assert job['message'] == ('Rollback also failed.' if saved_failure else
                             'HTTPS operation failed. Inspect host service diagnostics for the underlying error.')
    assert any(record.exc_info and record.exc_info[1] is failure for record in caplog.records)
    assert not handler.server.busy.locked()
