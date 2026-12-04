"""Role separation, backend authorization, and tool gateway boundaries."""
from itertools import combinations
from unittest.mock import Mock, patch

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from console.services.oidc_auth_service import Principal
from shared.permissions import APPLICATION_ROLES, PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE, console_access_allowed
from shared.tool_permissions import request_path, signoz_read_allowed, signoz_write_allowed


def test_every_role_combination():
    """
    GIVEN the application permissions fixtures used by this case.
    WHEN console_access_allowed() runs.
    THEN console_access_allowed() is truthy and console_access_allowed() equals
      PIPELINE_ADMIN_ROLE in roles.
    """
    for count in range(4):
        for roles in combinations(APPLICATION_ROLES, count):
            user = Principal('user', 'user', None, frozenset(roles))
            for method, path in [('GET', '/'), ('GET', '/services/signoz'), ('POST', '/admin/native-agent/test')]:
                assert console_access_allowed(user, method, path)
            for method in ('GET', 'POST'):
                for path in ('/services/backups', '/admin/https', '/admin/chat-clients', '/admin/ai'):
                    assert console_access_allowed(user, method, path) == (PIPELINE_ADMIN_ROLE in roles)
                for path in ('/admin/folders', '/admin/storage-sources', '/admin/indexing', '/admin/index-diagnostics',
                             '/admin/index-diagnostics/files', '/admin/index-diagnostics/login', '/admin/index-diagnostics/callback'):
                    assert console_access_allowed(user, method, path) == (INDEXING_ADMIN_ROLE in roles)
            assert not console_access_allowed(user, 'POST', '/admin/unclassified')
    legacy = Principal('user', 'user', None, frozenset({'rokorag-admin'}))
    assert not console_access_allowed(legacy, 'GET', '/admin/ai')


def test_audit_context_is_not_authorization():
    """
    GIVEN the application permissions case configured with request.
    WHEN pytest.raises() runs.
    THEN audit context is not authorization.
    """
    from app.services.console_storage_authorization import require_storage_administrator
    request = Request({'type': 'http', 'method': 'POST', 'headers': []})
    request.state.audit_context = Mock()
    with patch('app.services.console_storage_authorization.psycopg.connect'), \
         patch('app.services.console_storage_authorization.record_sync'), pytest.raises(HTTPException) as error:
        require_storage_administrator(request)
    assert error.value.status_code == 403


@pytest.mark.parametrize('path', ['/api/v2/users', '/api/v2/users/x/reset_password_tokens',
                                 '/api/v1/settings/ttl', '/api/v1/unclassified'])
def test_tools_do_not_grant_unlisted_get_requests(path):
    """
    GIVEN application permissions with the supplied path cases.
    WHEN signoz_read_allowed() runs.
    THEN signoz_read_allowed() is false or empty.
    """
    assert not signoz_read_allowed('GET', path)


def test_log_queries_are_reads_but_configuration_is_not():
    """
    GIVEN the application permissions fixtures used by this case.
    WHEN signoz_read_allowed() runs.
    THEN log queries are reads but configuration is not.
    """
    assert signoz_read_allowed('POST', '/api/v5/query_range')
    assert not signoz_read_allowed('POST', '/api/v1/dashboards')
    assert signoz_write_allowed('POST', '/api/v1/dashboards')
    assert not signoz_write_allowed('POST', '/api/v2/users')


@pytest.mark.parametrize('uri', ['/logs/%2e%2e/api', '/logs/../api', '//api', '/logs\\api', 'https://evil.test/logs'])
def test_ambiguous_forwarded_paths_are_denied(uri):
    """
    GIVEN application permissions with the supplied uri cases.
    WHEN request_path() runs.
    THEN ambiguous forwarded paths are denied.
    """
    assert request_path(uri) is None


def test_tool_authorization_checks_session_role_method_and_origin(monkeypatch):
    """
    GIVEN a signed-in user or pipeline administrator
    WHEN the gateway checks forwarded SigNoz browser requests
    THEN explorer reads succeed while unrelated paths and unauthorized writes are denied.
    """
    from console.main import authorize_tool
    from console.services.oidc_auth_service import OidcUnavailableError
    monkeypatch.setenv('SIGNOZ_PUBLIC_URL', 'https://example.test/logs/')
    monkeypatch.setenv('CONSOLE_PUBLIC_URL', 'https://example.test')
    auth = Mock()
    auth.authenticate.return_value = Principal('user', 'user', None, frozenset())
    def check(method, path, origin=''):
        request = Request({'type': 'http', 'method': 'GET', 'headers': [
            (b'cookie', b'rokorag_console_session=opaque'),
            (b'x-forwarded-method', method.encode()), (b'x-forwarded-uri', path.encode()),
            (b'origin', origin.encode())]})
        return authorize_tool(request, 'administrator').status_code
    with patch('console.main.oidc_auth_service', return_value=auth):
        assert check('POST', '/logs/api/v5/query_range') == 200
        assert check('POST', '/logs/api/v1/dashboards', 'https://example.test') == 403
        auth.authenticate.return_value = Principal('user', 'user', None, frozenset({PIPELINE_ADMIN_ROLE}))
        assert check('POST', '/logs/api/v1/authz/check') == 200
        for method in ('GET', 'HEAD'):
            for filename in ('translation', 'titles'):
                assert check(method, f'/logs/locales/en-US/{filename}.json?h=921a0256') == 200
        assert check('GET', '/logs/locales/en-US/other.json') == 403
        assert check('GET', '/logs/locales/en-US/nested/titles.json') == 403
        assert check('POST', '/logs/locales/en-US/titles.json') == 403
        assert check('PUT', '/logs/api/v1/authz/check', 'https://example.test') == 403
        assert check('POST', '/logs/api/v1/dashboards', 'https://evil.test') == 403
        assert check('POST', '/logs/api/v1/dashboards', 'https://example.test') == 200
        assert check('POST', '/logs/api/v2/users', 'https://example.test') == 403
        auth.authenticate.side_effect = OidcUnavailableError('offline')
        assert check('GET', '/logs/') == 503
        auth.authenticate.side_effect = None
        auth.authenticate.return_value = None
        assert check('GET', '/logs/') == 303
