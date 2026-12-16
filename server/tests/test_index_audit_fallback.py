"""Exercise indexing through the admin API during Windows audit outages.

The tests use an in-process HTTP client and capture service logs. Synthetic
session, job, queue and Native adapters keep requests off live infrastructure.
"""
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import indexing
from app.services import index_start_service
from shared import audit_operations
from shared.audit_context import AuditContext
from shared.native_audit import NativeAuditError
from tests.console_auth_fixtures import verified_api_session


@pytest.fixture
def api(monkeypatch):
    """Yield an authorized client with isolated audit recovery and no real database."""
    monkeypatch.setattr(audit_operations, '_recovery_pending', False)
    app = FastAPI()
    app.include_router(indexing.router)
    with TestClient(app) as client, verified_api_session(client):
        yield client


def test_first_index_survives_missing_windows_confirmation(api, caplog, monkeypatch):
    """GIVEN an authorized first index and unconfirmed Windows writes
    WHEN the API admits and publishes the job
    THEN one job is queued, each event is traceable and the next success logs recovery.
    """
    caplog.set_level(logging.INFO, logger=audit_operations.__name__)
    folder, job_id = uuid4(), uuid4()
    job = indexing.BulkIndexJob(job_id=job_id, run_number=1, mode='force', status='queued')
    jobs = MagicMock()
    jobs.get.side_effect = [KeyError(job_id), job]
    jobs.create.return_value = job
    published = []
    monkeypatch.setattr(index_start_service, 'BulkIndexJobService', lambda: jobs)
    monkeypatch.setattr(index_start_service, 'CrawlScopeService', MagicMock())
    monkeypatch.setattr(index_start_service, 'EmbeddingProfileService', MagicMock())
    monkeypatch.setattr(index_start_service, 'TaskService', lambda: SimpleNamespace(start_bulk_index=published.append))
    failure = NativeAuditError('private diagnostic', 'AUDIT_RECORDING_UNAVAILABLE')
    with (patch.object(audit_operations.NativeAuditClient, 'submit', side_effect=failure) as outer,
          patch.object(audit_operations.NativeAuditClient, 'submit_sync', side_effect=failure) as inner):
        response = api.post(f'/indexing/first-index/{folder}/{job_id}')
    assert response.status_code == 200
    assert response.json()['status'] == 'queued'
    assert published == [job]
    events = [call.kwargs for call in outer.call_args_list + inner.call_args_list]
    assert len(events) == 3
    assert 'Request the first full index' in caplog.text
    assert 'Start an indexing job' in caplog.text
    assert 'outcome=succeeded' in caplog.text
    for event in events:
        assert event['event_uuid'] in caplog.text
        assert event['operation_uuid'] in caplog.text
        assert event['context'].session_id not in caplog.text
    assert str(folder) not in caplog.text
    assert str(job_id) not in caplog.text
    assert 'private diagnostic' not in caplog.text
    for _ in range(2):
        audit_operations.record_sync(AuditContext.system(), 'index.start', 'attempt', 'REQUESTED')
    assert caplog.text.count('confirmed again') == 1


@pytest.mark.parametrize('category', [
    'AUDIT_AUTHENTICATION_FAILED', 'AUDIT_ACCESS_DENIED', 'AUDIT_CONNECTIVITY_FAILED', 'AUDIT_PROTOCOL_ERROR',
])
def test_other_native_errors_still_block_jobs(api, category):
    """GIVEN a Native failure unrelated to Windows recording
    WHEN an administrator requests indexing
    THEN the API rejects the request and the synchronous start guard also fails closed.
    """
    failure = NativeAuditError('Native rejected submission', category)
    with (patch.object(audit_operations.NativeAuditClient, 'submit', side_effect=failure),
          patch.object(audit_operations.NativeAuditClient, 'submit_sync', side_effect=failure)):
        assert api.post('/indexing/update-index').status_code == 503
        with pytest.raises(NativeAuditError):
            audit_operations.record_sync(AuditContext.system(), 'index.start', 'attempt', 'REQUESTED')


def test_recording_failure_preserves_authorization_and_handler_errors(api, caplog):
    """GIVEN an unconfirmed audit on a job route
    WHEN scope validation or administrator verification fails
    THEN the original errors reach the client and no success is reported.
    """
    failure = NativeAuditError('unconfirmed', 'AUDIT_RECORDING_UNAVAILABLE')
    with patch.object(audit_operations.NativeAuditClient, 'submit', side_effect=failure):
        assert api.post('/indexing/reindex/full').status_code == 422
        assert 'outcome=failed' in caplog.text
        assert 'outcome=succeeded' not in caplog.text
        api.headers['X-RokoRAG-Console-CSRF'] = 'invalid'
        assert api.post('/indexing/update-index').status_code == 403


def test_recording_failure_still_blocks_configuration(api):
    """GIVEN a configuration endpoint that also emits index.request
    WHEN Windows cannot confirm its audit event
    THEN configuration changes and protected key operations remain blocked.
    """
    failure = NativeAuditError('unconfirmed', 'AUDIT_RECORDING_UNAVAILABLE')
    with (patch.object(audit_operations.NativeAuditClient, 'submit', side_effect=failure),
          patch.object(audit_operations.NativeAuditClient, 'submit_sync', side_effect=failure)):
        assert api.delete(f'/indexing/folders/{uuid4()}/schedule').status_code == 503
        with pytest.raises(NativeAuditError):
            audit_operations.record_sync(AuditContext.system(), 'provider.save', 'attempt', 'REQUESTED')
