# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Public document delivery and browser authentication, separate from Console login."""
import hashlib
import hmac
import html
import re
import secrets
from uuid import UUID
from urllib.parse import quote
from pathlib import Path
import grpc
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, RedirectResponse, Response, JSONResponse
from shared.streaming_response import ClosingStreamingResponse
from app.services.console_storage_authorization import require_chat_administrator
from app.services.document_retrieval_service import DocumentUnavailable
from app.services.native_storage_service import NativeStorageError
from app.services.source_document_service import SourceDocuments, browser
from shared.source_documents import SourceDocumentSettings

from app.api.audited_admin_route import AuditedIdentityRoute

router = APIRouter(route_class=AuditedIdentityRoute, )
COOKIE = '__Host-rokorag_documents'
SECURITY = {'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff',
            'Content-Security-Policy': "default-src 'none'; form-action 'self'; frame-ancestors 'none'"}
# Explicit browser-viewable formats; active document formats remain downloads.
INLINE_MEDIA = {'pdf': 'application/pdf', 'txt': 'text/plain; charset=utf-8',
                'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
                'gif': 'image/gif', 'webp': 'image/webp', 'bmp': 'image/bmp',
                'avif': 'image/avif', 'ico': 'image/x-icon'}


def configuration(provider='claude'):
    settings = SourceDocumentSettings().get(provider) if provider == 'openai' else SourceDocumentSettings().get()
    if provider == 'direct':
        from shared.direct_mcp import active_configuration, origin
        active_configuration()
        settings['effective_origin'] = origin()
    if not settings['enabled'] or not settings['effective_origin']:
        raise HTTPException(404, 'Source document links are disabled or unconfigured')
    return settings


def page(title, body, status=200, script=''):
    headers = dict(SECURITY)
    nonce = secrets.token_hex(16)
    headers['Content-Security-Policy'] += "; style-src 'nonce-" + nonce + "'"
    if script:
        headers['Content-Security-Policy'] += "; connect-src 'self'; script-src 'nonce-" + nonce + "'"
        body += '<script nonce="' + nonce + '">' + script + '</script>'
    style = 'body{font:17px/1.6 system-ui,sans-serif;color:#172b40;background:#f1f5f9;margin:3rem auto;padding:1.5rem;max-width:42rem}h1{font-size:1.6rem}input,button,a{font:inherit}input{max-width:100%;box-sizing:border-box;padding:.6rem}button,a{color:#164e9c}button{padding:.6rem 1rem;cursor:pointer}a{display:inline-block;margin:.5rem 0}button:focus-visible,a:focus-visible,input:focus-visible{outline:3px solid #2563eb} [hidden]{display:none!important}'
    return HTMLResponse('<!doctype html><html><head><meta charset="utf-8"><title>' + html.escape(title) +
                        '</title><meta name="viewport" content="width=device-width, initial-scale=1">' +
                        '<style nonce="' + nonce + '">' + style + '</style>' +
                        '</head><body><h1>' + html.escape(title) + '</h1>' + body + '</body></html>',
                        status_code=status, headers=headers)


COPY_APPROVAL = Path(__file__).with_name('browser_approval.js').read_text(encoding='utf-8')


def redirect(path):
    return RedirectResponse(path, status_code=303, headers=SECURITY)


def set_session(response, session):
    response.set_cookie(COOKIE, session, max_age=7 * 86400, secure=True, httponly=True, samesite='lax', path='/')
    return response


def valid_session(value):
    return value if re.fullmatch(r'[0-9A-F]{64}', value or '') else ''


def start(document_id, provider='claude'):
    origin = configuration(provider)['effective_origin']
    result = browser('begin', origin=origin, document=str(UUID(str(document_id))))
    target = result.get('redirect') or '/documents/approval?document=' + str(UUID(str(document_id)))
    return set_session(redirect(target), result['session'])


def access_document(document_id, session, range_header='', head=False, if_range='', provider='claude'):
    configuration(provider)
    if not session:
        return Response(status_code=401, headers=SECURITY) if head else start(document_id, provider)
    from shared.chat_setup import observation_attempts
    attempts = observation_attempts(provider) if not head else []
    chatgpt_attempts = observation_attempts(provider, 'chatgpt') if provider == 'direct' and not head else []
    try:
        name, metadata, chunks, close = SourceDocuments().open(document_id, session, range_header, head, if_range)
    except grpc.RpcError as error:
        if error.code() == grpc.StatusCode.UNAUTHENTICATED:
            return Response(status_code=401, headers=SECURITY) if head else start(document_id, provider)
        code = {grpc.StatusCode.NOT_FOUND: 404, grpc.StatusCode.PERMISSION_DENIED: 404,
                grpc.StatusCode.OUT_OF_RANGE: 416, grpc.StatusCode.INVALID_ARGUMENT: 400,
                grpc.StatusCode.UNIMPLEMENTED: 503, grpc.StatusCode.DEADLINE_EXCEEDED: 504}.get(error.code(), 503)
        response = page('Document unavailable', '<p>The document could not be opened. Check your access or try again later.</p>', code)
        if code == 416:
            size = dict(error.trailing_metadata() or ()).get('source-size', '')
            if re.fullmatch(r'[0-9]{1,20}', size):
                response.headers['Content-Range'] = 'bytes */' + size
        return response
    except DocumentUnavailable:
        return page('Document unavailable', '<p>The document is unavailable or you do not have access.</p>', 404)
    suffix = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    media = INLINE_MEDIA.get(suffix, 'application/octet-stream')
    disposition = 'inline' if suffix in INLINE_MEDIA else 'attachment'
    safe_name = ''.join(c for c in name.replace('\\', '/').rsplit('/', 1)[-1] if ord(c) >= 32 and ord(c) != 127)[:255] or 'document'
    headers = {**SECURITY, 'Content-Length': str(metadata.length), 'Accept-Ranges': 'bytes', 'ETag': metadata.etag,
               'Content-Disposition': disposition + "; filename*=UTF-8''" + quote(safe_name, safe='')}
    if media.startswith('image/'):
        headers['Content-Security-Policy'] += "; img-src 'self'"
    if metadata.partial:
        headers['Content-Range'] = f'bytes {metadata.offset}-{metadata.offset + metadata.length - 1}/{metadata.size}'
    if head:
        close()
        return Response(status_code=206 if metadata.partial else 200, headers=headers, media_type=media)
    def observed_chunks():
        yield from chunks
        from shared.chat_setup import observe
        observe(provider, 'document', document=str(document_id), attempts=attempts)
        if chatgpt_attempts:
            observe(provider, 'document', document=str(document_id), attempts=chatgpt_attempts, local_client='chatgpt')
    return ClosingStreamingResponse(observed_chunks(), status_code=206 if metadata.partial else 200, media_type=media,
                             headers=headers, background=BackgroundTask(close))


class BrowserDispatch(BaseModel):
    action: str = Field(max_length=32)
    session: str = Field(default='', max_length=64)
    document: str = Field(default='', max_length=36)
    state: str = Field(default='', max_length=128)
    code: str = Field(default='', max_length=16384)
    csrf: str = Field(default='', max_length=64)
    method: str = Field(default='GET', pattern='^(GET|POST|HEAD)$')
    format: str = Field(default='', pattern='^(|json)$')


def approval_status(data, provider):
    configuration(provider)
    session = valid_session(data.session)
    if not session:
        return JSONResponse({'state': 'expired'}, headers=SECURITY)
    try:
        result = browser('poll', session=session)
        if result['approved']:
            return JSONResponse({'state': 'approved', 'redirect': '/d/' + str(UUID(result['document']))}, headers=SECURITY)
        return JSONResponse({'state': 'waiting'}, headers=SECURITY)
    except NativeStorageError as error:
        return JSONResponse({'state': 'expired' if error.status == 401 else 'unavailable'},
                            status_code=200 if error.status == 401 else 503, headers=SECURITY)
    except (KeyError, ValueError, TypeError):
        return JSONResponse({'state': 'unavailable'}, status_code=503, headers=SECURITY)


def dispatch(data, provider='claude'):
    if data.format:
        if data.action != 'session' or data.method != 'GET':
            raise HTTPException(400, 'Invalid status request')
        return approval_status(data, provider)
    configuration(provider)
    session = valid_session(data.session)
    if data.action == 'login' and data.method == 'GET':
        return start(data.document, provider)
    if data.action == 'logout' and data.method == 'POST':
        if not session or not hmac.compare_digest(data.csrf, hashlib.sha256(session.encode()).hexdigest()):
            raise HTTPException(403, 'Invalid browser request')
        browser('logout', session=session)
        response = page('Signed out', '<p>This browser no longer has source-document access.</p>')
        response.delete_cookie(COOKIE, path='/', secure=True, httponly=True, samesite='lax')
        return response
    if not session:
        return page('Sign-in required', '<p>Open the document citation again to sign in.</p>', 401)
    if data.action == 'callback' and data.method == 'GET':
        result = browser('callback', session=session, state=data.state, code=data.code)
        return redirect('/d/' + str(UUID(result['document'])))
    if data.action in {'approval', 'session'} and data.method == 'GET':
        result = browser('poll', session=session)
        if data.action == 'approval' and result['approved']:
            return redirect('/d/' + str(UUID(result['document'])))
        if result['approved']:
            csrf = hashlib.sha256(session.encode()).hexdigest()
            return page('Source document browser access', '<p>This browser is authorized.</p><form method="post" action="/documents/logout">'
                        f'<input type="hidden" name="csrf" value="{csrf}"><button>Sign out</button></form>')
        document = str(UUID(result['document']))
        return page('One-time browser approval',
                    '<p>This browser needs permission to open your documents, separately from your chat connection.</p>'
                    '<p>Copy this code and paste it into <strong>step 4 of the RokoRAG setup wizard</strong>. '
                    'Select <strong>Approve this browser</strong>, then return to this tab.</p>'
                    '<p><label for="approval-code">Browser approval code</label><br>'
                    '<input id="approval-code" readonly size="34" autocomplete="off" spellcheck="false" value="' +
                    html.escape(result['approval'], quote=True) + '"> '
                    '<button id="copy-code" type="button">Copy code</button></p>'
                    '<p id="copy-status" role="status" aria-live="polite"></p>'
                    '<p id="approval-status" role="status">Waiting for approval. Your document will open automatically.</p>'
                    '<p><a id="approval-restart" hidden href="/documents/login?document=' + document + '">Get a new code</a></p>'
                    '<p>Already finished setup? In the RokoRAG Console, use <strong>Chat clients → Approve browser access</strong>.</p>'
                    '<p>This code expires after five minutes. Approve only a request you initiated.</p>'
                    '<noscript><p>After approving the code, select <a href="">Check approval</a>. '
                    '<a href="/documents/login?document=' + document + '">Get a new code</a> if it has expired.</p></noscript>',
                    script=COPY_APPROVAL)
    raise HTTPException(404)


@router.post('/api/v1/documents/browser/dispatch')
def dispatch_browser(data: BrowserDispatch, request: Request):
    try:
        return dispatch(data, request.headers.get('x-rokorag-chat-provider', 'claude'))
    except NativeStorageError as error:
        if error.status == 401 and data.document:
            try:
                document = str(UUID(data.document))
            except ValueError:
                raise HTTPException(400, 'Invalid document request') from None
            return page('Browser approval expired', '<p>Get a new code for your document, then approve it in RokoRAG.</p>'
                        '<a href="/documents/login?document=' + document + '">Get a new code</a>', 401)
        return page('Browser access unavailable', '<p>Open the original citation to sign in again, or try later if Native is unavailable.</p>',
                    401 if error.status == 401 else 503)
    except ValueError:
        raise HTTPException(400, 'Invalid document request') from None


@router.api_route('/d/{document_id}', methods=['GET', 'HEAD'])
def document(document_id: UUID, request: Request):
    try:
        return access_document(document_id, valid_session(request.cookies.get(COOKIE)), request.headers.get('range', ''), request.method == 'HEAD', request.headers.get('if-range', ''), request.headers.get('x-rokorag-chat-provider', 'claude'))
    except NativeStorageError:
        return page('Document service unavailable', '<p>Try again later.</p>', 503)


@router.api_route('/documents/{action}', methods=['GET', 'POST'])
async def browser_page(action: str, request: Request):
    values = dict(request.query_params)
    request.scope['query_string'] = b''  # Authorization codes must not enter access logs.
    if request.method == 'POST':
        async with request.form() as form:
            values = dict(form)
    data = BrowserDispatch(action=action, session=request.cookies.get(COOKIE, ''), method=request.method,
                           **{k: v for k, v in values.items() if k in {'document', 'code', 'state', 'csrf', 'format'}})
    return await run_in_threadpool(dispatch_browser, data, request)


class BrowserAdmin(BaseModel):
    operation: str = Field(pattern='^(approve|revoke|status)$')
    code: str = Field(default='', max_length=32)


@router.post('/api/v1/documents/browser/admin', dependencies=[Depends(require_chat_administrator)])
def browser_admin(data: BrowserAdmin):
    if data.operation == 'approve':
        raise HTTPException(410, 'Reopen the citation and sign in. Browser approval codes are no longer used.')
    try:
        return browser(data.operation, code=data.code.strip().upper())
    except NativeStorageError as error:
        raise HTTPException(error.status, 'Browser operation could not be completed') from None
