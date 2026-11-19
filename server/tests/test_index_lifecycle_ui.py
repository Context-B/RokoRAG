"""Admin controls require confirmation before changing index coverage or retention."""
import asyncio
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from console import main


@pytest.mark.parametrize('action', ['delete', 'restore'])
def test_prior_actions_require_confirmation(action):
    request = Mock(form=AsyncMock(return_value={}))
    with patch('app.services.index_version_service.IndexVersionService') as service, \
         patch.object(main, 'embedding_config_response') as response:
        asyncio.run(main.manage_prior_index(request, uuid4(), action))
    service.assert_not_called()
    assert 'Confirm' in response.call_args.kwargs['error']


def test_partial_switch_requires_confirmation():
    request = Mock(form=AsyncMock(return_value={}))
    with patch.object(main, 'EmbeddingRebuildService') as service, \
         patch.object(main, 'embedding_config_response') as response:
        asyncio.run(main.activate_partial_index(request, uuid4()))
    service.assert_not_called()
    assert 'coverage' in response.call_args.kwargs['error']


def test_confirmed_partial_switch_uses_requested_operation():
    from shared.audit_context import AuditContext
    from tests.console_auth_fixtures import administrator_principal, confirmed_native_audit

    context = AuditContext.from_principal(administrator_principal())
    request = Mock(form=AsyncMock(return_value={'confirm': 'yes'}))
    request.state.audit_context = context
    job = uuid4()
    with confirmed_native_audit(), patch.object(main, 'EmbeddingRebuildService') as service, \
         patch.object(main, 'embedding_config_response'):
        asyncio.run(main.activate_partial_index(request, job))
    assert service.call_args.kwargs['audit_context'] == context
    service.return_value.activate_partial.assert_called_once_with(job)


def test_lifecycle_renders_coverage_retention_and_unknown_capacity():
    html = main.templates.env.get_template('admin/partials/index_lifecycle.html').render(
        has_pending_rebuild=False, lifecycle={
            'retention_days': 7, 'estimate': {'estimated_bytes': 1048576, 'free_bytes': None},
            'versions': [{'id': 'active', 'role': 'active'},
                         {'id': 'prior', 'role': 'prior', 'profile': {'model_reference': 'Cohere'},
                          'documents': 100, 'created_at': '2026-10-25', 'expires_at': '2026-11-01'}]})
    assert 'at least 99%' in html
    assert 'Re-index stored chunks' in html
    assert 'Full rebuild from sources' in html
    assert 'Prior model:</strong> Cohere' in html
    assert 'You can delete it now if you are happy with the active index.' in html
    assert '/index/prior/restore' in html
    assert '/index/prior/delete' in html
    assert 'name="days" type="text"' in html
