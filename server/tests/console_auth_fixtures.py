"""Authenticated identity fixtures for Console behavior tests, never deployment bypasses."""
from types import SimpleNamespace
from contextlib import contextmanager
from unittest.mock import Mock, patch
from shared.audit_context import AuditContext


def administrator_principal():
    return SimpleNamespace(is_pipeline_administrator=True, is_indexing_administrator=True, is_identity_administrator=True, roles={'rokorag-pipeline-admin', 'rokorag-indexing-admin', 'rokorag-identity-admin'}, issuer='https://identity.test', subject='test-admin', audit_session_id='12345678-1234-1234-1234-123456789abc', username='test-admin')


def administrator_session():
    service = Mock()
    service.authenticate.return_value = administrator_principal()
    service.csrf_is_valid.return_value = True
    return patch('console.main.oidc_auth_service', return_value=service)


@contextmanager
def confirmed_native_audit():
    def confirm(**event):
        return event['event_uuid']

    with patch('shared.audit_operations.NativeAuditClient.submit_sync', side_effect=confirm), \
         patch('shared.audit_operations.NativeAuditClient.submit', side_effect=confirm):
        yield


def add_audit_context(app):
    @app.middleware('http')
    async def audit_context(request, call_next):
        request.state.audit_context = AuditContext.from_principal(administrator_principal())
        with confirmed_native_audit():
            return await call_next(request)
