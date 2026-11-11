# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Safe diagnostics for wire-level tool discovery, distinct from SDK cache reads."""
import hashlib
import json
import logging
from pathlib import Path
from uuid import uuid4

from mcp.types import ListToolsRequest

logger = logging.getLogger(__name__)


class DiscoveryDiagnostics:
    def __init__(self, server, provider):
        self.server = server
        self.provider = provider
        self.instance = str(uuid4())
        self.fingerprint = None

    def emit(self, event, **fields):
        logger.info('MCP_DISCOVERY %s', json.dumps({
            'event': event, 'provider': self.provider, 'instance': self.instance,
            'fingerprint': self.fingerprint, **fields,
        }, sort_keys=True))

    async def startup(self):
        tools = await self.server.list_tools()
        digest = hashlib.sha256()
        root = Path(__file__).resolve().parent
        for path in sorted(root.rglob('*.py')):
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(b'\0')
            digest.update(path.read_bytes().replace(b'\r\n', b'\n'))
            digest.update(b'\0')
        manifest = [tool.model_dump(mode='json', exclude_none=True) for tool in tools]
        digest.update(json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode())
        self.fingerprint = digest.hexdigest()
        self.emit('startup', tools=[tool.name for tool in tools])

    def install(self):
        # Wrap the dispatch handler, not FastMCP.list_tools: the SDK also invokes
        # this handler with None while populating its tool cache during calls.
        handlers = self.server._mcp_server.request_handlers
        original = handlers[ListToolsRequest]

        async def discovery(request):
            if not isinstance(request, ListToolsRequest):
                return await original(request)
            exchange = str(uuid4())  # Never log the caller-controlled JSON-RPC ID.
            self.emit('request', exchange=exchange)
            try:
                response = await original(request)
            except Exception as error:
                self.emit('failure', exchange=exchange, exception_type=type(error).__name__)
                raise
            self.emit('response', exchange=exchange, tools=[tool.name for tool in response.root.tools])
            return response

        handlers[ListToolsRequest] = discovery
