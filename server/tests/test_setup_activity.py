"""Existing connectors can prove authenticated activity without a new OAuth grant."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from mcp.server.auth.provider import AccessToken
from mcp.types import CallToolRequest, ListToolsRequest

from app.api.routes.chat_oauth import router
from mcp_service.config import Settings
from mcp_service.server import create_server
from mcp_service.setup_activity import SetupActivity


def test_wire_refresh_records_success_but_not_startup_or_denied_requests():
    """
    GIVEN the setup activity case configured with server and token.
    WHEN the client sends POST /mcp.
    THEN wire refresh records success but not startup or denied requests.
    """
    server = create_server(Settings('http://backend', issuer='https://rag.example.test', provider='claude'))
    token = AccessToken(token='private-token', client_id='claude', scopes=['rokorag.search'],
                        resource='https://rag.example.test/mcp')
    attempt = str(uuid4())
    report = AsyncMock(return_value={'attempts': [attempt]})
    with patch('mcp_service.auth.NativeTokenVerifier.verify_token', AsyncMock(return_value=token)), \
         patch.object(SetupActivity, 'report', report):
        with TestClient(server.streamable_http_app(), base_url='http://localhost:8025') as client:
            report.assert_not_called()
            headers = {'Accept': 'application/json, text/event-stream', 'MCP-Protocol-Version': '2025-03-26'}
            request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}
            assert client.post('/mcp', json=request, headers=headers).status_code == 401
            report.assert_not_called()
            response = client.post('/mcp', json=request, headers={**headers, 'Authorization': 'Bearer private-token'})
            assert response.status_code == 200 and response.json()['result']['tools']
    assert [call.args for call in report.call_args_list] == [
        ('private-token', {'operation': 'tools/list'}),
        ('private-token', {'operation': 'tools/list', 'attempt': attempt})]


@pytest.mark.parametrize('failure', ['none', 'tool_error', 'exception', 'cache'])
def test_successful_tool_dispatch_only(failure):
    """
    GIVEN setup activity with the supplied failure cases.
    WHEN pytest.raises() runs.
    THEN RuntimeError is raised and asyncio.run() is result.
    """
    attempt = str(uuid4())
    result = SimpleNamespace(root=SimpleNamespace(isError=failure == 'tool_error'))
    original = AsyncMock(return_value=result)
    if failure == 'exception':
        original.side_effect = RuntimeError('tool failed')
    handlers = {ListToolsRequest: original, CallToolRequest: original}
    activity = SetupActivity(SimpleNamespace(provider='claude'))
    activity.report = AsyncMock(return_value={'attempts': [attempt]})
    activity.install(SimpleNamespace(_mcp_server=SimpleNamespace(request_handlers=handlers)))
    request = None if failure == 'cache' else CallToolRequest(method='tools/call', params={'name': 'search', 'arguments': {}})
    with patch('mcp_service.setup_activity.get_access_token', return_value=SimpleNamespace(token='secret')):
        if failure == 'exception':
            with pytest.raises(RuntimeError):
                asyncio.run(handlers[CallToolRequest](request))
        else:
            assert asyncio.run(handlers[CallToolRequest](request)) is result
    assert activity.report.call_count == (2 if failure == 'none' else 0 if failure == 'cache' else 1)


def test_internal_activity_requires_valid_token_and_only_fixed_operations():
    """
    GIVEN the setup activity case configured with app and store.
    WHEN the client sends POST /api/v1/chat/claude/setup-activity.
    THEN internal activity requires valid token and only fixed operations.
    """
    app = FastAPI(); app.include_router(router)
    store = Mock(); attempt = uuid4()
    store.activity_attempts.return_value = [{'attempt': attempt}]
    with TestClient(app) as client, patch('shared.chat_setup.SetupStore', return_value=store), \
         patch('app.api.routes.search.native_identity', return_value=(Mock(), 'secret')) as validate:
        response = client.post('/api/v1/chat/claude/setup-activity', json={'operation': 'tools/list'},
                               headers={'Authorization': 'Bearer secret'})
        assert response.json() == {'attempts': [str(attempt)]}
        validate.assert_called_once_with('Bearer secret', 'claude')
        assert response.headers['cache-control'] == 'no-store'
        client.post('/api/v1/chat/claude/setup-activity', json={'operation': 'tools/list', 'attempt': str(attempt)})
        store.record_activity.assert_called_once_with(str(attempt), 'secret', 'tools/list', 'claude')
        assert client.post('/api/v1/chat/claude/setup-activity', json={'operation': 'arbitrary'}).status_code == 422
        store.reset_mock(); validate.side_effect = HTTPException(401)
        assert client.post('/api/v1/chat/claude/setup-activity', json={'operation': 'tools/list'}).status_code == 401
        store.record_activity.assert_not_called(); store.activity_attempts.assert_not_called()


def test_reporting_failure_is_best_effort(caplog):
    """
    GIVEN the setup activity case configured with activity.
    WHEN asyncio.run() runs.
    THEN reporting failure is best effort.
    """
    def unavailable(request):
        return httpx.Response(503)
    activity = SetupActivity(SimpleNamespace(backend_url='http://backend', provider='claude'), httpx.MockTransport(unavailable))
    assert asyncio.run(activity.report('private-token', {'operation': 'tools/list'})) == {}
    assert 'verification unavailable' in caplog.text
    assert 'private-token' not in caplog.text


@pytest.mark.parametrize('result', [[], {'attempts': None}, {'attempts': ['not-a-uuid']}, {'attempts': 'wrong'}])
def test_invalid_activity_backend_response_cannot_break_mcp(result):
    """
    GIVEN setup activity with the supplied result cases.
    WHEN asyncio.run() runs.
    THEN invalid activity backend response cannot break MCP.
    """
    activity = SetupActivity(SimpleNamespace(backend_url='http://backend', provider='claude'),
                             httpx.MockTransport(lambda request: httpx.Response(200, json=result)))
    assert asyncio.run(activity.report('private-token', {'operation': 'tools/list'})) == {}
