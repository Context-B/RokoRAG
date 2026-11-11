"""Gate every direct request on current administrator intent and Native's lease."""
import httpx
from starlette.responses import Response
from shared.direct_mcp import read_lease


class DirectAccess:
    def __init__(self, app, settings):
        self.app, self.settings = app, settings

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http' and scope['path'] != '/healthz':
            lease = read_lease()
            status = 503
            if lease.get('origin') == self.settings.issuer:
                try:
                    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
                        result = await client.get(self.settings.backend_url + '/api/v1/chat/direct/status')
                    if result.status_code == 200 and result.json() == {'ready': True, 'origin': self.settings.issuer}:
                        return await self.app(scope, receive, send)
                    status = 404 if result.status_code == 404 else 503
                except (httpx.HTTPError, ValueError):
                    pass
            elif lease and not lease.get('origin'):
                status = 404
            return await Response(status_code=status, headers={'Cache-Control': 'no-store'})(scope, receive, send)
        await self.app(scope, receive, send)
