# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Narrow public document relay; never forwards arbitrary backend paths or headers."""
from uuid import UUID
import httpx
from starlette.responses import Response
from shared.streaming_response import ClosingStreamingResponse
from starlette.background import BackgroundTask

COOKIE = '__Host-rokorag_documents'


def add_document_routes(server, settings):
    async def forward(request, document_id=None):
        from shared.identity_routing import require_connection_host
        try:
            require_connection_host(request, settings.issuer)
        except ValueError:
            return Response('This hostname does not match the connection.', status_code=400)
        client = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=5), follow_redirects=False)
        upstream = None
        try:
            headers = {'Accept-Encoding': 'identity'}
            if settings.provider in {'direct', 'openai'}:
                headers['X-RokoRAG-Chat-Provider'] = settings.provider
            cookie = request.cookies.get(COOKIE, '')
            if len(cookie) == 64 and all(c in '0123456789ABCDEF' for c in cookie):
                headers['Cookie'] = COOKIE + '=' + cookie
            if document_id is not None:
                path = '/d/' + str(UUID(document_id))
                if request.headers.get('range'):
                    headers['Range'] = request.headers['range'][:128]
                if request.headers.get('if-range'):
                    headers['If-Range'] = request.headers['if-range'][:128]
                outgoing = client.build_request(request.method, settings.backend_url + path, headers=headers)
            else:
                action = request.path_params['action']
                if action not in {'login', 'callback', 'approval', 'session', 'logout'}:
                    return Response(status_code=404)
                values = dict(request.query_params)
                if request.method == 'POST':
                    body = bytearray()
                    async for part in request.stream():
                        body.extend(part)
                        if len(body) > 1024:
                            return Response(status_code=413)
                    from urllib.parse import parse_qsl
                    values = dict(parse_qsl(body.decode('utf-8'), max_num_fields=4))
                data = {k: v for k, v in values.items() if k in {'document', 'code', 'state', 'csrf'}}
                if action == 'session' and request.method == 'GET' and values.get('format') == 'json':
                    data['format'] = 'json'
                if sum(len(v) for v in data.values()) > 17000:
                    return Response(status_code=413)
                data.update(action=action, session=cookie, method=request.method)
                # Put OAuth codes in the body, never the backend URL/access log.
                outgoing = client.build_request('POST', settings.backend_url + '/api/v1/documents/browser/dispatch', json=data, headers=headers)
            upstream = await client.send(outgoing, stream=True)
            location = upstream.headers.get('location', '')
            if location and settings.provider != 'direct':
                from mcp_service.public_login import check_url
                try:
                    check_url(location)
                except ValueError:
                    await upstream.aclose()
                    await client.aclose()
                    return Response('Public document sign-in is unavailable. Check the remote sign-in configuration.',
                                    status_code=503, headers={'Cache-Control': 'no-store'})
            if upstream.status_code == 303 and location.startswith('/documents/approval?document='):
                from mcp_service.personal_login import enabled
                if await enabled():
                    from starlette.responses import RedirectResponse
                    from urllib.parse import parse_qs, urlsplit
                    document = str(UUID(parse_qs(urlsplit(location).query)['document'][0]))
                    await upstream.aclose()
                    await client.aclose()
                    return RedirectResponse('/personal/document?document=' + document, status_code=303,
                                            headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
            allowed = {'content-type', 'content-length', 'content-disposition', 'content-range', 'accept-ranges', 'etag',
                       'cache-control', 'referrer-policy', 'content-security-policy', 'x-content-type-options', 'location', 'set-cookie'}
            response_headers = {k: v for k, v in upstream.headers.items() if k in allowed}
            async def close():
                await upstream.aclose()
                await client.aclose()
            async def chunks():
                try:
                    async for part in upstream.aiter_raw():
                        yield part
                finally:
                    await close()
            return ClosingStreamingResponse(chunks(), status_code=upstream.status_code, headers=response_headers,
                                     background=BackgroundTask(close))
        except (ValueError, UnicodeError):
            return Response(status_code=400)
        except httpx.HTTPError:
            return Response('Document service unavailable', status_code=503, headers={'Cache-Control': 'no-store'})
        finally:
            if upstream is None:
                await client.aclose()

    @server.custom_route('/d/{document_id}', methods=['GET', 'HEAD'])
    async def document(request):
        return await forward(request, request.path_params['document_id'])

    @server.custom_route('/documents/{action}', methods=['GET', 'POST'])
    async def browser(request):
        return await forward(request)
