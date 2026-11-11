# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Tunnel-facing OAuth endpoints; Native remains the authorization server."""
import json
import asyncio
import time
from uuid import uuid4
from starlette.requests import ClientDisconnect
from contextlib import asynccontextmanager

import logging

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.auth.middleware.bearer_auth import RequireAuthMiddleware
from starlette.responses import JSONResponse
from shared.oauth_diagnostics import error_code, error_details, grant_type, sanitize


logger = logging.getLogger(__name__)
from starlette.routing import Route

LIMIT = 32768
BODY_TIMEOUT_SECONDS = 15


def public_chatgpt(settings):
    return settings.provider == 'openai'


class OAuthMCP(FastMCP):
    public_origin = None

    async def list_tools(self):
        tools = await super().list_tools()
        # Advertise required authorization in both descriptor and compatibility metadata.
        schemes = [{'type': 'oauth2', 'scopes': ['rokorag.search']}]
        return [tool.model_copy(update={'securitySchemes': schemes,
                'meta': {**(tool.meta or {}), 'securitySchemes': schemes}}) for tool in tools]

    async def call_tool(self, name, arguments):
        from mcp_service.errors import tool_failure
        try:
            return await super().call_tool(name, arguments)
        except Exception as error:
            return tool_failure(error)

    def streamable_http_app(self):
        app = super().streamable_http_app()
        diagnostics = getattr(self, 'discovery_diagnostics', None)
        if diagnostics is not None:
            original_lifespan = app.router.lifespan_context

            @asynccontextmanager
            async def lifespan(application):
                await diagnostics.startup()
                async with original_lifespan(application) as state:
                    yield state

            app.router.lifespan_context = lifespan
        path = '/.well-known/oauth-protected-resource/mcp'
        # Public chat services advertise their own HTTPS discovery endpoint.
        origin = self.public_origin or self.identity_settings.issuer
        from mcp_service.errors import ErrorResponses
        app.add_middleware(ErrorResponses, origin=origin)
        if self.identity_settings.provider == 'direct':
            from mcp_service.direct import DirectAccess
            app.add_middleware(DirectAccess, settings=self.identity_settings)
        challenge = origin + path
        for route in app.router.routes:
            if (getattr(route, 'path', None) == self.settings.streamable_http_path
                    and isinstance(getattr(route, 'endpoint', None), RequireAuthMiddleware)):
                route.endpoint.resource_metadata_url = challenge
        # Replace SDK metadata with Native's provider-specific resource document.
        async def resource(request):
            return await forward(self.identity_settings, request, 'resource')
        app.router.routes = [Route(path, resource, methods=['GET'])] + [
            route for route in app.router.routes if getattr(route, 'path', None) != path]
        return app


async def forward(settings, request, operation):
    from shared.chat_providers import provider_path
    headers = {'Cache-Control': 'no-store', 'Pragma': 'no-cache'}
    body = bytearray()
    exchange = str(uuid4())
    headers['X-Request-ID'] = exchange
    started = time.monotonic()
    # Record framing only: never log OAuth bodies, credentials, or query strings.
    logger.info('OAuth request %s operation=%s expect_continue=%s content_length=%s chunked=%s',
                exchange, operation, request.headers.get('expect', '').lower() == '100-continue',
                int(request.headers['content-length']) if request.headers.get('content-length', '').isascii()
                and request.headers.get('content-length', '').isdigit() and len(request.headers['content-length']) <= 9 else None,
                request.headers.get('transfer-encoding', '').lower() == 'chunked')
    try:
        async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
            async for part in request.stream():
                body.extend(part)
                if len(body) > LIMIT:
                    return JSONResponse({'error': 'invalid_request'}, status_code=413, headers=headers)
    except (TimeoutError, ClientDisconnect) as error:
        logger.warning('OAuth request %s body_failed=%s bytes=%s elapsed=%.3f',
                       exchange, type(error).__name__, len(body), time.monotonic() - started)
        return JSONResponse({'error': 'invalid_request', 'error_description': 'OAuth request body was not received completely.',
                             'request_id': exchange}, status_code=408, headers=headers)
    logger.info('OAuth request %s body_complete bytes=%s elapsed=%.3f', exchange, len(body), time.monotonic() - started)
    if operation == 'authorize':
        body = request.url.query.encode('ascii')
        if len(body) > LIMIT:
            return JSONResponse({'error': 'invalid_request'}, status_code=413, headers=headers)
    content_type = request.headers.get('content-type', '').split(';')[0].lower()
    expected = {'token': 'application/x-www-form-urlencoded', 'register': 'application/json', 'windows': 'application/json'}
    if operation in expected and content_type != expected[operation]:
        return JSONResponse({'error': 'invalid_request'}, status_code=415, headers=headers)
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            async with client.stream('POST', settings.backend_url + '/api/v1/chat' + provider_path(settings.provider) + '/oauth/' + operation,
                                     content=bytes(body), headers={'Content-Type': content_type, 'X-Request-ID': exchange}) as response:
                from mcp_service.errors import retry_after
                retry = retry_after(response.headers.get('retry-after'))
                if retry:
                    headers['Retry-After'] = retry
                data = bytearray()
                async for part in response.aiter_bytes():
                    data.extend(part)
                    if len(data) > LIMIT:
                        raise ValueError()
                if response.status_code not in (200, 201) and not 400 <= response.status_code <= 599:
                    raise ValueError()
                try:
                    value = json.loads(data)
                except ValueError:
                    if response.status_code < 400:
                        raise
                    value = {'error': 'temporarily_unavailable' if response.status_code >= 500 or response.status_code == 429 else 'invalid_request',
                             'request_id': exchange}
                if not isinstance(value, dict):
                    raise ValueError()
                if response.status_code >= 400:
                    logger.warning('OAuth response request_id=%s provider=%s operation=%s grant_type=%s status=%s error=%s details=%s',
                                   exchange, settings.provider, operation,
                                   grant_type(bytes(body).decode('utf-8', errors='replace')) if operation == 'token' else 'none',
                                   response.status_code, sanitize(error_code(value), bytes(body).decode('utf-8', errors='replace')),
                                   error_details(value, bytes(body).decode('utf-8', errors='replace')))
                if operation == 'authorize' and response.status_code == 200:
                    from shared.chat_providers import authorization_response
                    from shared.direct_mcp import read_lease
                    callbacks = read_lease().get('callbacks', []) if settings.provider == 'direct' else None
                    result = authorization_response(value, settings.issuer, callbacks, settings.provider)
                    if settings.provider != 'direct':
                        from mcp_service.public_login import check_response
                        check_response(result.headers, result.body)
                    return result
                if operation == 'metadata' and response.status_code == 200:
                    if settings.provider != 'direct':
                        from mcp_service.public_login import check_metadata
                        check_metadata(value)
                    # Enterprise metadata comes from the configured Native provider.
                    if value.get('issuer', '').startswith('https://login.microsoftonline.com/') or 'authorization_grant_profiles_supported' in value:
                        return JSONResponse(value, headers=headers)
                    # Native supplies the provider's browser authorization URL.
                    origin = settings.issuer
                    value['token_endpoint'] = origin + '/oauth/token'
                    value['registration_endpoint'] = origin + '/oauth/register'
                    # Native's generic OpenIddict discovery includes capabilities
                    # that its restricted ChatGPT registration/consent handlers do
                    # not accept. Advertise the actual public-client contract.
                    value['token_endpoint_auth_methods_supported'] = ['none']
                    value['scopes_supported'] = ['rokorag.search', 'offline_access']
                    value['code_challenge_methods_supported'] = ['S256']
                    value['grant_types_supported'] = ['authorization_code', 'refresh_token']
                    value['response_types_supported'] = ['code']
                    value['response_modes_supported'] = ['query']
                    for name in ('jwks_uri', 'revocation_endpoint', 'introspection_endpoint'):
                        value.pop(name, None)
                if operation == 'resource' and response.status_code == 200 and settings.provider != 'direct':
                    from mcp_service.public_login import check_url
                    if value.get('resource') != settings.resource:
                        raise ValueError('Unexpected public MCP resource')
                    for address in value.get('authorization_servers', []):
                        check_url(address)
                        if not address.startswith('https://'):
                            raise ValueError('Invalid public authorization server')
                return JSONResponse(value, status_code=response.status_code, headers=headers)
    except (httpx.HTTPError, ValueError) as error:
        logger.warning('OAuth metadata forwarding failed: %s', type(error).__name__, exc_info=True)
        status = 504 if isinstance(error, httpx.TimeoutException) else 502
        return JSONResponse({'error': 'temporarily_unavailable', 'request_id': exchange}, status_code=status, headers=headers)


def add_routes(server, settings):
    server.identity_settings = settings
    if settings.provider in {'claude', 'direct'} or public_chatgpt(settings):
        @server.custom_route('/oauth/windows', methods=['POST'])
        async def windows(request):
            from mcp_service.personal_login import enabled
            try:
                if await enabled():
                    return JSONResponse({'error': 'sign_in_required', 'error_description': 'Install the current local connector and sign in through your browser.'}, status_code=401)
            except (httpx.HTTPError, ValueError):
                return JSONResponse({'error': 'temporarily_unavailable'}, status_code=503)
            # Native discovers its Windows service identity. Preserve that initial
            # challenge unchanged; the public MCP hostname is not the SSPI target.
            return await forward(settings, request, 'windows')

        @server.custom_route('/oauth/authorize', methods=['GET'])
        async def authorize(request):
            if 'approval' not in request.query_params:
                from mcp_service.personal_login import enabled, relay
                try:
                    if await enabled():
                        return await relay(settings, request, 'authorize')
                except (httpx.HTTPError, ValueError):
                    return JSONResponse({'error': 'temporarily_unavailable'}, status_code=503)
            return await forward(settings, request, 'authorize')

    @server.custom_route('/.well-known/oauth-authorization-server', methods=['GET'])
    async def metadata(request):
        return await forward(settings, request, 'metadata')

    # ChatGPT also probes OpenID Connect discovery during connector OAuth.
    @server.custom_route('/.well-known/openid-configuration', methods=['GET'])
    async def openid_metadata(request):
        return await forward(settings, request, 'metadata')

    @server.custom_route('/oauth/token', methods=['POST'])
    async def token(request):
        return await forward(settings, request, 'token')

    @server.custom_route('/oauth/register', methods=['POST'])
    async def register(request):
        return await forward(settings, request, 'register')
