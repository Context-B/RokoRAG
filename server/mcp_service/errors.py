# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Safe, machine-readable failures at both the MCP and HTTP boundaries."""
import json
import logging
from contextvars import ContextVar
from shared.http_errors import retry_after
from uuid import uuid4

from starlette.responses import JSONResponse

request_failure = ContextVar('mcp_request_failure', default=None)
MESSAGES = {
    400: ('invalid_request', 'Correct the request before retrying.'),
    401: ('authentication_required', 'Refresh authorization or sign in again, then retry.'),
    403: ('access_denied', 'Access is not permitted. Renewing the token will not grant permission.'),
    404: ('not_found', 'The requested document or resource is unavailable.'),
    408: ('request_timeout', 'The request timed out. Retry a read operation with a bounded retry limit.'),
    409: ('document_changed', 'Restart document retrieval without the previous cursor.'),
    413: ('request_too_large', 'Reduce the request size before retrying.'),
    415: ('unsupported_content_type', 'Correct the request content type.'),
    422: ('invalid_arguments', 'Check the tool arguments. For an expired cursor, restart without a cursor.'),
    429: ('rate_limited', 'Wait before retrying; honor retry_after and limit retries.'),
    500: ('internal_error', 'Report the request_id so the server failure can be investigated.'),
    502: ('upstream_error', 'An upstream service failed. Retry later with a bounded retry limit.'),
    503: ('service_unavailable', 'A required service is unavailable. Retry later with a bounded retry limit.'),
    504: ('upstream_timeout', 'A required service timed out. Retry later with a bounded retry limit.'),
}


class BackendFailure(Exception):
    def __init__(self, message, status_code=503, retry=None):
        super().__init__(message)
        self.status_code = status_code
        self.retry = retry_after(retry)
        state = request_failure.get()
        self.request_id = state['request_id'] if state else str(uuid4())

    def payload(self):
        status = self.status_code if isinstance(self.status_code, int) and 400 <= self.status_code <= 599 else 502
        code, guidance = MESSAGES.get(status, ('http_error', 'Report the status and request_id to the administrator.'))
        return {'code': code, 'status': status, 'message': str(self),
                'guidance': guidance, 'retryable': status in {408, 429, 502, 503, 504},
                'retry_after': self.retry, 'request_id': self.request_id}

    def headers(self, origin):
        headers = {'Cache-Control': 'no-store', 'X-Request-ID': self.request_id}
        if self.status_code == 401:
            headers['WWW-Authenticate'] = ('Bearer error="invalid_token", resource_metadata="'
                                         + origin + '/.well-known/oauth-protected-resource/mcp", '
                                         'error_description="Sign in to RokoRAG again to continue."')
        if self.retry:
            headers['Retry-After'] = self.retry
        return headers


class ErrorResponses:
    """Keep tool failures from losing their HTTP status in the SDK's JSON response.

    The shared request-local dictionary also reaches SDK child tasks. No token or
    backend response body is retained. This server uses stateless JSON responses.
    """
    def __init__(self, app, origin):
        self.app, self.origin = app, origin

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        state = {'request_id': str(uuid4()), 'failure': None, 'origin': self.origin}
        reset = request_failure.set(state)
        started = False

        async def outgoing(message):
            nonlocal started
            if message['type'] == 'http.response.start':
                started = True
                failure = state['failure']
                if failure:
                    headers = dict(message.get('headers', []))
                    headers.update({key.lower().encode(): value.encode() for key, value in failure.headers(self.origin).items()})
                    message = {**message, 'status': failure.payload()['status'], 'headers': list(headers.items())}
            await send(message)
        try:
            await self.app(scope, receive, outgoing)
        except Exception as error:
            if started:
                raise
            failure = error if isinstance(error, BackendFailure) else BackendFailure('Unexpected MCP server failure.', 500)
            logging.getLogger(__name__).error('MCP failure request_id=%s status=%s exception=%s',
                                            failure.request_id, failure.payload()['status'], type(error).__name__)
            await JSONResponse({'error': failure.payload()}, status_code=failure.payload()['status'],
                               headers=failure.headers(self.origin))(scope, receive, send)
        finally:
            request_failure.reset(reset)


def tool_failure(error):
    from mcp.types import CallToolResult, TextContent
    # FastMCP wraps exceptions as ToolError; retain the typed original cause.
    failure = error
    while failure is not None and not isinstance(failure, BackendFailure):
        failure = failure.__cause__
    if failure is None:
        raise error
    state = request_failure.get()
    if state is not None:
        state['failure'] = failure
    payload = failure.payload()
    metadata = None
    if failure.status_code == 401 and state is not None:
        metadata = {'mcp/www_authenticate': [failure.headers(state['origin'])['WWW-Authenticate']]}
    logging.getLogger(__name__).warning('MCP tool failure request_id=%s status=%s code=%s',
                                       failure.request_id, payload['status'], payload['code'])
    return CallToolResult(isError=True, content=[TextContent(type='text', text=json.dumps({'error': payload}))],
                          structuredContent={'error': payload}, _meta=metadata)
