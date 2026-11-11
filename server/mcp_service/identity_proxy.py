"""Publish Keycloak login only through a configured MCP tunnel.

Keycloak resolves this connection's hostname. Forwarded headers are generated
from configured connection state, never accepted from the browser.
"""
import httpx
from starlette.responses import Response
from mcp_service.public_login import check_discovery, check_response


def allowed_path(path):
    if '%' in path or '\\' in path or any(part in {'.', '..', ''} for part in path.split('/')):
        return False
    return (path.startswith('resources/') or path.startswith('realms/rokorag/login-actions/')
            or path in {'realms/rokorag/.well-known/openid-configuration',
                        'realms/rokorag/protocol/openid-connect/auth',
                        'realms/rokorag/protocol/openid-connect/certs'}
            or path.startswith('realms/rokorag/protocol/openid-connect/3p-cookies/')
            or path.startswith('realms/rokorag/protocol/openid-connect/login-status-iframe'))


def add_routes(server, settings):
    @server.custom_route('/identity/{path:path}', methods=['GET', 'POST'])
    async def identity(request):
        from shared.identity_routing import proxy_headers, require_connection_host
        try:
            require_connection_host(request, settings.issuer)
        except ValueError:
            return Response('This hostname does not match the connection.', status_code=400)
        path = request.path_params['path']
        if not allowed_path(path):
            return Response(status_code=404)
        query = request.url.query
        request.scope['query_string'] = b''
        if len(query) > 18000:
            return Response(status_code=413)
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > 1024 * 1024:
                return Response(status_code=413)
        headers = {**proxy_headers(settings.issuer + '/identity'), 'Accept-Encoding': 'identity'}
        for name in ('content-type', 'accept', 'accept-language', 'origin'):
            if name in request.headers:
                headers[name] = request.headers[name]
        cookies = {name: value for name, value in request.cookies.items()
                   if name.startswith(('AUTH_SESSION_ID', 'KC_', 'KEYCLOAK_'))}
        try:
            async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
                # Require discovery to agree with this connection, not merely any
                # public hostname. Stale configuration must never switch origins.
                discovery = await client.get('http://keycloak:8080/realms/rokorag/.well-known/openid-configuration', headers=headers)
                discovery.raise_for_status()
                check_discovery(discovery.json(), settings.issuer + '/identity/realms/rokorag')
                async with client.stream(request.method, 'http://keycloak:8080/' + path + ('?' + query if query else ''),
                                         content=bytes(body), headers=headers, cookies=cookies) as upstream:
                    content = bytearray()
                    async for part in upstream.aiter_bytes():
                        content.extend(part)
                        if len(content) > 4 * 1024 * 1024:
                            return Response(status_code=502)
                    check_response(upstream.headers, bytes(content), settings.issuer)
                    if path.endswith('/.well-known/openid-configuration'):
                        import json
                        check_discovery(json.loads(content), settings.issuer + '/identity/realms/rokorag')
                    response = Response(bytes(content), status_code=upstream.status_code)
                    allowed = {'content-type', 'location', 'set-cookie', 'content-security-policy',
                               'x-content-type-options', 'x-frame-options'}
                    for name, value in upstream.headers.multi_items():
                        if name in allowed:
                            response.headers.append(name, value)
                    response.headers['Cache-Control'] = 'no-store'
                    response.headers['Referrer-Policy'] = 'no-referrer'
                    return response
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            import logging
            from uuid import uuid4
            reference = uuid4().hex
            # Exceptions from HTTP libraries can include authorization query strings.
            logging.getLogger(__name__).warning('Identity proxy failed reference=%s stage=login-route error_type=%s', reference, type(error).__name__)
            return Response('Sign-in is temporarily unavailable. Diagnostic reference: ' + reference, status_code=503,
                            headers={'Cache-Control': 'no-store'})
