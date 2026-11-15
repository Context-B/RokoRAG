"""Authenticated identity fixtures for Console behavior tests, never deployment bypasses."""
from types import SimpleNamespace
from unittest.mock import Mock, patch


def administrator_session():
    service = Mock()
    service.authenticate.return_value = SimpleNamespace(is_pipeline_administrator=True, is_indexing_administrator=True, is_identity_administrator=True, roles={'rokorag-pipeline-admin', 'rokorag-indexing-admin', 'rokorag-identity-admin'}, issuer='https://identity.test', subject='test-admin', audit_session_id='12345678-1234-1234-1234-123456789abc', username='test-admin')
    service.csrf_is_valid.return_value = True
    return patch('console.main.oidc_auth_service', return_value=service)
