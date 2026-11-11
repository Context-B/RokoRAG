"""Expose only Personal login operations, never arbitrary Console routes."""
import httpx
from starlette.responses import Response
from mcp_service.public_login import check_response

CONSOLE = 'http://console:8010'
COOKIE = '__Host-rokorag_personal_login'


async def enabled():
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        response = await client.get(CONSOLE + '/personal/mode')
        response.raise_for_status()
        value = response.json()
        if type(value.get('personal')) is not bool:
            raise ValueError('Invalid identity status')
        return value['personal']


async def relay(settings, request, action):
    from shared.identity_routing import require_connection_host
    try:
        require_connection_host(request, settings.issuer)
    except ValueError:
        return Response('This hostname does not match the connection.', status_code=400)
    if action not in {'authorize', 'callback', 'document'} or settings.provider not in {'claude', 'openai', 'direct'}:
        return Response(status_code=404)
    values = dict(request.query_params)
    query = request.url.query
    request.scope['query_string'] = b''
    if len(query) > 18000:
        return Response(status_code=413)
    data = {'cookie': request.cookies.get(COOKIE, ''), 'origin': settings.issuer}
    if action == 'authorize':
        data['query'] = query
    else:
        data.update({k: v for k, v in values.items() if k in {'state', 'code', 'document'}})
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            async with client.stream('POST', CONSOLE + '/personal/' + settings.provider + '/' + action, json=data) as upstream:
                body = bytearray()
                async for part in upstream.aiter_bytes():
                    body.extend(part)
                    if len(body) > 65536:
                        raise ValueError('Oversize login response')
                allowed = {'location', 'content-type', 'cache-control', 'referrer-policy',
                           'content-security-policy', 'x-content-type-options', 'set-cookie'}
                if settings.provider != 'direct':
                    check_response(upstream.headers, bytes(body), settings.issuer)
                response = Response(bytes(body), status_code=upstream.status_code)
                # Preserve separate Set-Cookie headers for login and document sessions.
                for name, value in upstream.headers.multi_items():
                    if name in allowed:
                        response.headers.append(name, value)
                return response
    except (httpx.HTTPError, ValueError):
        return Response('Sign-in is unavailable. Try the connection or document link again.', status_code=503,
                        headers={'Cache-Control': 'no-store'})


def add_routes(server, settings):
    @server.custom_route('/personal/{action}', methods=['GET'])
    async def login(request):
        return await relay(settings, request, request.path_params['action'])
