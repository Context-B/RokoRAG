"""Authenticated identity fixtures for Console behavior tests, never deployment bypasses."""
from types import SimpleNamespace
from unittest.mock import Mock, patch


def administrator_session():
    service = Mock()
    service.authenticate.return_value = SimpleNamespace(is_administrator=True, username='test-admin')
    service.csrf_is_valid.return_value = True
    return patch('console.main.oidc_auth_service', return_value=service)
