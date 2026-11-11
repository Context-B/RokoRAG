"""Report successful authenticated MCP wire requests for setup/repair confirmation.

Only the backend stores evidence. Snapshot the active attempt before dispatch so
an in-flight request cannot accidentally verify a subsequently restarted wizard.
"""
import logging
from uuid import UUID

import httpx
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.types import CallToolRequest, ListToolsRequest

logger = logging.getLogger(__name__)


class SetupActivity:
    def __init__(self, settings, transport=None):
        self.settings = settings
        self.transport = transport

    async def report(self, token, payload):
        try:
            headers = {'Authorization': 'Bearer ' + token}
            if self.settings.provider == 'direct':
                from mcp_service.local_client import current
                headers['X-RokoRAG-Local-Client'] = current()
            async with httpx.AsyncClient(timeout=3, transport=self.transport) as client:
                response = await client.post(self.settings.backend_url + '/api/v1/chat/' + self.settings.provider + '/setup-activity',
                    headers=headers, json=payload)
                response.raise_for_status()
                result = response.json()
                if not isinstance(result, dict):
                    raise ValueError('Invalid setup activity response')
                if 'attempt' not in payload:
                    attempts = result.get('attempts')
                    if not isinstance(attempts, list) or len(attempts) > 1:
                        raise ValueError('Invalid setup activity attempts')
                    return {'attempts': [str(UUID(attempt)) for attempt in attempts if isinstance(attempt, str)]}
                return result
        except (httpx.HTTPError, ValueError):
            logger.warning('Chat setup activity verification unavailable', exc_info=True)
            return {}

    def install(self, server):
        from mcp_service.oauth import public_chatgpt
        if self.settings.provider not in {'claude', 'direct'} and not public_chatgpt(self.settings):
            return
        handlers = server._mcp_server.request_handlers
        for request_type, operation in ((ListToolsRequest, 'tools/list'), (CallToolRequest, 'tools/call')):
            original = handlers[request_type]

            async def observed(request, original=original, request_type=request_type, operation=operation):
                # The SDK also invokes list-tools locally to fill its cache.
                access = get_access_token() if isinstance(request, request_type) else None
                tracking = await self.report(access.token, {'operation': operation}) if access else {}
                response = await original(request)
                if access and not getattr(response.root, 'isError', False):
                    for attempt in tracking.get('attempts', []):
                        await self.report(access.token, {'operation': operation, 'attempt': attempt})
                return response

            handlers[request_type] = observed
