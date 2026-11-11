"""Relay the setup challenge to the backend; MCP containers have no database access."""
import logging
from uuid import UUID
import httpx
from starlette.responses import JSONResponse
from shared.oauth_diagnostics import request_id


async def forward_challenge(settings, request, transport=None):
    exchange = request_id(request.headers.get('x-request-id'))
    headers = {'Cache-Control': 'no-store', 'X-Request-ID': exchange}
    try:
        attempt = str(UUID(request.path_params['attempt']))
    except (ValueError, KeyError):
        return JSONResponse({'error': 'not_found'}, status_code=404, headers=headers)
    if settings.provider not in {'claude', 'openai'}:
        return JSONResponse({'error': 'not_found'}, status_code=404, headers=headers)
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=False, transport=transport) as client:
            async with client.stream('GET', settings.backend_url + '/api/v1/chat/' + settings.provider + '/setup/' + attempt,
                                     headers={'X-Request-ID': exchange}) as response:
                if response.status_code == 404:
                    return JSONResponse({'error': 'not_found'}, status_code=404, headers=headers)
                response.raise_for_status()
                body = bytearray()
                async for part in response.aiter_bytes():
                    body.extend(part)
                    if len(body) > 4096:
                        raise ValueError('Oversized setup response')
                import json
                challenge = str(UUID(json.loads(body)['challenge']))
                return JSONResponse({'challenge': challenge}, headers=headers)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        logging.getLogger(__name__).exception('Setup backend request failed request_id=%s', exchange)
        headers['X-RokoRAG-Setup-Error'] = 'backend_unavailable'
        return JSONResponse({'error': 'setup_backend_unavailable', 'request_id': exchange}, status_code=503, headers=headers)
