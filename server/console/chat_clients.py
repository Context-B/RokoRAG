"""Serve chat-client administration through the Console router.

Admin pages and setup actions contact the backend and Native services. Submitted
secrets are never rendered back to the browser.
"""
from shared.audit_operations import call as audit_call
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import asyncio
import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request as UrlRequest, urlopen
from uuid import uuid4
from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates
from shared.chat_clients import ChatClientStore, CLOUDFLARE_ENDPOINT
from shared.model_sources import ModelSourceError
from shared.provider_credentials import ProviderCredentialClient, ProviderCredentialError

router = APIRouter()
from console.services.backend_authorization import open_authorized
from console.chat_wizard import install as install_wizard
install_wizard(router)
templates = Jinja2Templates(directory='console/templates')


@router.get('/admin/chat-clients/browser-access')
def browser_access(request: Request):
    return templates.TemplateResponse(request=request, name='admin/browser_approval.html',
        context={'approval_action': '/admin/chat-clients/browser-access'}, headers={'Cache-Control': 'no-store'})


@router.post('/admin/chat-clients/browser-access')
async def approve_browser_access(request: Request):
    from fastapi.responses import JSONResponse
    from console.browser_approval import approve
    try:
        async with request.form() as form:
            message = await approve(request, form)
        return JSONResponse({'approved': True, 'message': message}, headers={'Cache-Control': 'no-store'})
    except ValueError as error:
        return JSONResponse({'error': str(error)}, status_code=400, headers={'Cache-Control': 'no-store'})


@router.get('/admin/chat-clients/citations')
@router.post('/admin/chat-clients/citations')
async def citation_settings(request: Request):
    from shared.source_documents import SourceDocumentSettings
    error, message, notice, settings = '', '', '', {'enabled': True, 'origin': '', 'effective_origin': ''}
    try:
        store = SourceDocumentSettings()
        if request.method == 'POST':
            async with request.form() as form:
                action = str(form.get('action', ''))
                if action == 'save':
                    audit_call(request.state.audit_context, 'configuration.change', 'citation_settings', lambda: store.save(form.get('enabled') == 'on', str(form.get('origin', ''))))
                    message = 'Citation settings saved.'
                elif action in {'approve', 'revoke'}:
                    if action == 'approve':
                        # Preserve old bookmarks/submissions without the settings-page detour.
                        from console.browser_approval import approve
                        from fastapi.responses import JSONResponse
                        return JSONResponse({'approved': True, 'message': await approve(request, form)}, headers={'Cache-Control': 'no-store'})
                    headers = {'X-RokoRAG-Console-Session': request.cookies.get('rokorag_console_session', ''),
                               'X-RokoRAG-Console-CSRF': request.headers.get('x-csrf-token', '') or getattr(request.state, 'csrf_token', '')}
                    base = os.environ.get('ROKORAG_URL', 'http://rokorag:8000').rstrip('/')
                    status, _ = await asyncio.to_thread(_post_chat, base + '/api/v1/documents/browser/admin',
                        {'operation': action, 'code': str(form.get('code', '')).strip().upper()}, headers)
                    if status != 200:
                        raise ValueError('Browser request could not be completed. Check the code and Native availability.')
                    message = 'Browser access approved. Return to the document tab.' if action == 'approve' else 'All browser access revoked.'
                else:
                    raise ValueError('Unknown action.')
        settings = store.get()
        if settings['enabled'] and settings['effective_origin']:
            headers = {'X-RokoRAG-Console-Session': request.cookies.get('rokorag_console_session', ''),
                       'X-RokoRAG-Console-CSRF': request.headers.get('x-csrf-token', '') or getattr(request.state, 'csrf_token', '')}
            base = os.environ.get('ROKORAG_URL', 'http://rokorag:8000').rstrip('/')
            status, capability = await asyncio.to_thread(_post_chat, base + '/api/v1/documents/browser/admin', {'operation': 'status'}, headers)
            if status == 404:
                notice = 'Source document support requires matching updated Native and Docker apps. Rebuild and update both.'
            elif status != 200 or capability.get('supported') is not True:
                notice = 'Source links are unavailable. Check Native connectivity and chat identity configuration.'
    except (ModelSourceError, ValueError, OSError) as exception:
        error = str(exception)
    return templates.TemplateResponse(request=request, name='admin/source_documents.html',
        context=dict(settings=settings, error=error, message=message, notice=notice))


@router.get('/admin/chat-clients/identity')
@router.post('/admin/chat-clients/identity')
async def identity_settings(request: Request):
    error, message, settings = '', '', {}
    direct = request.query_params.get('provider') == 'direct'
    identity_route = '/api/v1/chat/direct/identity/' if direct else '/api/v1/chat/identity/'
    try:
        base = os.environ.get('ROKORAG_URL', 'http://rokorag:8000').rstrip('/')
        headers = {'X-RokoRAG-Console-Session': request.cookies.get('rokorag_console_session', ''),
                   'X-RokoRAG-Console-CSRF': request.headers.get('x-csrf-token', '') or getattr(request.state, 'csrf_token', '')}
        status, result = await asyncio.to_thread(_post_chat, base + identity_route + 'status', None, headers)
        if status == 200:
            settings = result
            if request.method == 'POST':
                mode = settings.get('mode')
                if mode not in {'entra', 'okta'}:
                    error = 'Identity settings are read-only while Single Windows user is active.'
                else:
                    async with request.form() as form:
                        submitted = {name: str(form.get(name, '')).strip() for name in
                                     ('mode', 'tenantId', 'clientId', 'oktaOrigin', 'oktaClientId', 'sidAttribute', 'managedClientId', 'oktaKeyId')}
                        if submitted['mode'] != mode:
                            raise ValueError('Identity mode is deployment-owned')
                        submitted['sidCacheMinutes'] = int(str(form.get('sidCacheMinutes', '30')))
                        payload = {'settings': submitted, 'secret': str(form.get('secret', '')).strip(),
                                   'managedSecret': str(form.get('managedSecret', '')).strip()}
                    route = identity_route if direct else ('/api/v1/chat/claude/identity/' if mode == 'okta' else identity_route)
                    status, result = await asyncio.to_thread(_post_chat, base + route + 'configure', payload, headers)
                    if status == 200:
                        settings = result
                        message = 'Identity provider details saved. The active mode is selected by deployment configuration.'
                    else:
                        error = 'Unable to save identity settings. Check Native and verify the configuration.'
        else:
            error = 'Unable to load identity settings. Check Native and verify the configuration.'
    except (OSError, ValueError):
        error = 'Identity configuration unavailable. Check settings and Native connectivity.'
    return templates.TemplateResponse(request=request, name='admin/chat_identity.html',
        context={'settings': settings, 'error': error, 'message': message, 'direct': direct}, headers={'Cache-Control': 'no-store'})


def page(request, *, editing=None, error='', message='', partial=False, picker=False, step=None):
    if picker:
        try:
            rows = ChatClientStore().clients()
        except ModelSourceError:
            rows = []
            error = 'Unable to load existing connections. Check database connectivity.'
        return templates.TemplateResponse(request=request, name='admin/chat_client_picker.html',
            context={'error': error, 'clients': rows, 'configured': {r.get('provider', 'openai') for r in rows}}, headers={'Cache-Control': 'no-store'})
    if editing and not partial:
        from console.chat_wizard import render
        return render(request, editing, error=error, message=message, step=step)
    step = step or request.query_params.get('step', 'connection')
    if step not in {'connection', 'finalize', 'authorize', 'test', 'manage'}:
        step = 'connection'
    store = ChatClientStore()
    try:
        rows = store.clients()
    except ModelSourceError:
        rows = []
        error = 'Chat client configuration unavailable. Check database migrations and connectivity.'
    response = templates.TemplateResponse(request=request,
        name='admin/partials/chat_clients.html' if partial else 'admin/chat_clients.html',
        context=dict(clients=rows, editing=editing, error=error, message=message,
                     local_setup=local_setup_summary(), chatgpt_local_setup=local_setup_summary('chatgpt'),
                     picker=picker, configured={r.get('provider', 'openai') for r in rows},
                     step=step,
                     mcp_enabled=os.environ.get('MCP_ENABLED', 'true') == 'true'))
    response.headers['Cache-Control'] = 'no-store'
    return response


def local_setup_summary(client='claude'):
    from shared.local_claude import LocalClaudeStore, LocalChatgptStore
    from shared.direct_mcp import DirectMcpStore, origin
    try:
        row = (LocalChatgptStore() if client == 'chatgpt' else LocalClaudeStore()).get()
        if row:
            direct = DirectMcpStore().get()
            from shared.local_claude import local_integrations
            row['direct_revision'] = direct['revision']
            row['enabled'] = direct['enabled'] and any(c['enabled'] for c in local_integrations(direct.get('clients', []), client))
            row['current'] = direct['enabled'] and direct['ready'] and row['revision'] == direct['revision'] and row['endpoint'] == origin()+'/mcp'
        return row
    except (ModelSourceError, ValueError, OSError):
        return None


def approval_result(request, *, message='', error=''):
    response = templates.TemplateResponse(request=request,
        name='admin/partials/chat_approval_result.html',
        context=dict(message=message, error=error))
    response.headers['Cache-Control'] = 'no-store'
    return response


def _post_approval(url, code, headers, provider='openai'):
    return _post_chat(url, {'code': code, 'provider': provider}, headers)


def _post_chat(url, payload, headers, *, limit=4096, timeout=15):
    """Post JSON with Console credentials and return a bounded status/payload pair.

    Settings operations expect small responses. Search callers supply a larger
    byte limit and timeout for ranked passages and Native file checks.
    """
    request = UrlRequest(url, data=json.dumps(payload).encode('utf-8'), method='POST',
        headers={'Content-Type': 'application/json', **headers})
    try:
        response = open_authorized(request, timeout=timeout, opener=urlopen)
    except HTTPError as error:
        response = error
    with response:
        body = response.read(limit + 1)
        if len(body) > limit:
            raise ValueError('Chat management response is too large.')
        return response.status, json.loads(body) if body else {}


@router.get('/admin/chat-clients')
def index(request: Request):
    return page(request)


@router.get('/admin/chat-clients/status')
def status(request: Request):
    return page(request, partial=True)


@router.get('/admin/chat-clients/new')
def new(request: Request, provider: str = ''):
    if provider == 'claude' and request.query_params.get('method') == 'local':
        from urllib.parse import urlencode
        from fastapi.responses import RedirectResponse
        return RedirectResponse('/admin/chat-clients/local?' + urlencode({'name': request.query_params.get('name', 'Claude - Local Windows')}), status_code=303)
    if provider == 'openai' and request.query_params.get('method') == 'local':
        from urllib.parse import urlencode
        from fastapi.responses import RedirectResponse
        return RedirectResponse('/admin/chat-clients/local-chatgpt?' + urlencode({'name': request.query_params.get('name', 'ChatGPT - Local Windows')}), status_code=303)
    if not provider:
        return page(request, picker=True)
    if provider not in {'openai', 'claude'}:
        return page(request, error='Unknown chat provider.')
    try:
        if any(r.get('provider', 'openai') == provider for r in ChatClientStore().clients()):
            return page(request, error='This chat type is already configured. Use Manage connection.')
    except ModelSourceError:
        return page(request, error='Unable to load configured clients. Check database connectivity.')
    return page(request, editing=dict(name=request.query_params.get('name', '').strip()[:120] or ('Claude - Cloudflare' if provider == 'claude' else 'ChatGPT - Cloudflare'), tunnel_id='', id='', credential='new', enabled=True,
        provider=provider, public_origin=''))


@router.post('/admin/chat-clients/approve')
async def approve(request: Request):
    form = await request.form()
    try:
        provider = str(form.get('provider') or 'openai')
        if form.get('client_id'):
            row = ChatClientStore().get(str(form['client_id']))
            if not row:
                return approval_result(request, error='Connection no longer exists. Reload the list.')
            provider = row.get('provider', 'openai')
            if row.get('credential_endpoint') == CLOUDFLARE_ENDPOINT and not row.get('runtime_ready'):
                return approval_result(request, error='Verify the public address and wait for Native acknowledgement before authorizing this client.')
        if provider not in {'openai', 'claude'}:
            return approval_result(request, error='Unknown chat provider.')
        code = str(form.get('code') or '').strip().upper()
        if not re.fullmatch(r'[0-9A-F]{32}', code) or form.get('confirm') != 'yes':
            return approval_result(request, error='Enter the approval code and confirm that you initiated this request.')
        status, response = await asyncio.to_thread(_post_approval,
            os.environ.get('ROKORAG_URL', 'http://rokorag:8000').rstrip('/') + '/api/v1/chat/approve', code, {
                'X-RokoRAG-Console-Session': request.cookies.get('rokorag_console_session', ''),
                'X-RokoRAG-Console-CSRF': request.headers.get('x-csrf-token', '')}, provider)
        if status == 200 and response.get('approved') is True:
            cloudflare_approval = bool(form.get('client_id') and row.get('credential_endpoint') == CLOUDFLARE_ENDPOINT)
            if cloudflare_approval or provider == 'claude':
                from shared.chat_setup import observe
                await asyncio.to_thread(observe, provider, 'approval')
            return approval_result(request, message='Access approved. Return to the authorization page and select Continue after approval.')
        if status == 409:
            return approval_result(request, error='Approval denied: the code may have expired or already been used. Restart authorization in Claude or ChatGPT for a fresh code. If it still fails, check that Native runs under the Windows account bound to this single-user installation.')
        if status == 403:
            return approval_result(request, error='Approval requires a signed-in RokoRAG administrator, unless this deployment explicitly uses development no-auth mode.')
        if status == 410:
            return approval_result(request, error='Reconnect the chat client and sign in to RokoRAG. Approval codes are no longer used.')
        return approval_result(request, error='Unable to approve access. Check your administrator session and Native connectivity.')
    except (OSError, ValueError, ModelSourceError):
        return approval_result(request, error='Unable to reach the approval service. Retry with a fresh request if necessary.')
    finally:
        await form.close()


@router.post('/admin/chat-clients/revoke')
async def revoke(request: Request):
    form = await request.form()
    try:
        provider = str(form.get('provider') or '')
        if form.get('client_id'):
            row = ChatClientStore().get(str(form['client_id']))
            if not row:
                return approval_result(request, error='Connection no longer exists. Reload the list.')
            provider = row.get('provider', 'openai')
        if provider not in {'openai', 'claude', 'all'} or form.get('confirm') != 'yes':
            return approval_result(request, error='Choose a provider and confirm revocation.')
        status, response = await asyncio.to_thread(_post_chat,
            os.environ.get('ROKORAG_URL', 'http://rokorag:8000').rstrip('/') + '/api/v1/chat/revoke',
            {'provider': provider}, {'X-RokoRAG-Console-Session': request.cookies.get('rokorag_console_session', ''),
            'X-RokoRAG-Console-CSRF': request.headers.get('x-csrf-token', '')})
        if status == 200 and response.get('revoked') is True:
            if provider in {'claude', 'openai', 'all'}:
                from shared.chat_setup import SetupStore
                store = SetupStore()
                store.query("DELETE FROM ai.chat_setup WHERE client_id IN (SELECT id FROM ai.chat_clients WHERE provider=%s OR %s='all')", (provider, provider), fetch=False)
            return approval_result(request, message='Access revoked. A new connection requires approval.')
        return approval_result(request, error='Revocation was not completed. Check Native connectivity and retry.')
    except (OSError, ValueError, ModelSourceError):
        return approval_result(request, error='Unable to reach Native. Revocation is not confirmed.')
    finally:
        await form.close()


@router.get('/admin/chat-clients/{client_id}/edit')
def edit(request: Request, client_id: str):
    try:
        row = ChatClientStore().get(client_id)
        if row:
            row['credential'] = f"{row['credential_id']}|{row['credential_endpoint']}"
        return page(request, editing=row, error='' if row else 'Connection no longer exists.')
    except (ModelSourceError, ValueError):
        return page(request, error='Unable to load connection.')


@router.get('/admin/chat-clients/{client_id}/connection-status')
def connection_status(request: Request, client_id: str):
    try:
        row = ChatClientStore().get(client_id)
        if not row:
            return approval_result(request, error='Connection no longer exists. Return to the client list.')
        response = templates.TemplateResponse(request=request,
            name='admin/partials/chat_connection_status.html', context={
                      'client': row, 'suppress_continue': request.query_params.get('step') == 'authorize'})
        response.headers['Cache-Control'] = 'no-store'
        return response
    except (ModelSourceError, ValueError):
        return approval_result(request, error='Connection status unavailable. Retrying automatically.')


@router.post('/admin/chat-clients')
async def save(request: Request):
    form = await request.form()
    draft = {k: str(form.get(k) or '') for k in ('id','name','tunnel_id','credential','provider','public_origin')}
    draft['provider'] = draft['provider'] or 'openai'
    draft['enabled'] = form.get('enabled') == 'on'
    key = str(form.get('api_key') or '').strip()
    stored = False
    try:
        store = ChatClientStore()
        existing = await asyncio.to_thread(store.get, draft['id']) if draft['id'] else None
        if draft['id'] and (not existing or existing.get('provider', 'openai') != draft['provider']):
            raise ModelSourceError('Connection no longer exists or its provider changed. Reload the page.')
        if any(r.get('provider', 'openai') == draft['provider'] and str(r['id']) != draft['id'] for r in store.clients()):
            raise ModelSourceError('This chat type is already configured. Manage the existing connection.')
        draft['public_origin'] = existing.get('public_origin', '') if existing else ''
        if os.environ.get('MCP_ENABLED', 'true') != 'true':
            raise ModelSourceError('Enable MCP in deployment before adding a tunnel.')
        if draft['credential'] == 'new':
            if not key:
                raise ModelSourceError('Enter the Cloudflare tunnel token.')
            credential_id, endpoint = str(uuid4()), CLOUDFLARE_ENDPOINT
        elif existing and draft['credential'] == f"{existing['credential_id']}|{CLOUDFLARE_ENDPOINT}":
            credential_id, endpoint = str(existing['credential_id']), CLOUDFLARE_ENDPOINT
        else:
            raise ModelSourceError('Use the saved Cloudflare token or enter a replacement.')
        data = store.validate(dict(id=draft['id'] or str(uuid4()), name=draft['name'],
            tunnel_id=draft['tunnel_id'], credential_id=credential_id, credential_endpoint=endpoint,
            enabled=draft['enabled'], provider=draft['provider'], public_origin=draft['public_origin']))
        if key and (len(key.encode()) > 2560 or any(c.isspace() for c in key)):
            raise ModelSourceError('API keys must contain no whitespace and be at most 2560 bytes.')
        def persist():
            nonlocal stored
            if key:
                with store.credential_update(credential_id, endpoint):
                    ProviderCredentialClient(audit_context=request.state.audit_context).store(credential_id, endpoint, key)
                stored = True
            elif not ProviderCredentialClient(audit_context=request.state.audit_context).call('Status', credential_id, endpoint).available:
                raise ModelSourceError('No key available in Native storage. Enter a replacement here.')
            store.save_client(data)
        await asyncio.to_thread(audit_call, request.state.audit_context, 'configuration.change', 'save', lambda: persist())
        data['credential'] = f'{credential_id}|{endpoint}'
        return page(request, editing=data,
                    step='connection',
                    message=(('Connection changes saved. ' + ('New credential stored in Native. ' if key else 'Stored credential retained. ') +
                              'The secret field is cleared after saving. Tunnel status below updates automatically; saving does not authorize ChatGPT or Claude.')
                             if existing else 'Connection saved. Continue with the instructions below. Credentials remain in Native storage.'))
    except ModelSourceError as exc:
        return page(request, editing=draft, error=('Key stored, but settings were not saved. ' if stored else '')+str(exc))
    except (ProviderCredentialError, ValueError):
        return page(request, editing=draft, error='Unable to save. Check Native connectivity and settings. Retry an interrupted key save; it may have reached Native.')
    finally:
        key = ''
        await form.close()


@router.post('/admin/chat-clients/{client_id}/{action}')
def action(request: Request, client_id: str, action: str):
    try:
        audit_call(request.state.audit_context, 'identity.settings', client_id,
                   lambda: ChatClientStore().action(client_id, action), recovery=action in {'delete', 'disable', 'revoke'})
        if request.headers.get('hx-target') == 'connection-status':
            return connection_status(request, client_id)
        if request.query_params.get('step') in {'connection', 'finalize', 'authorize', 'test', 'manage'} and action not in {'delete', 'verified'}:
            row = ChatClientStore().get(client_id)
            if row:
                row['credential'] = f"{row['credential_id']}|{row['credential_endpoint']}"
            return page(request, editing=row, message='Request queued. Connection status updates automatically.')
        return page(request, message='Request saved. Changes apply automatically; removing a connection retains shared Native credentials.')
    except (ModelSourceError, ValueError) as exc:
        if request.headers.get('hx-target') == 'connection-status':
            return approval_result(request, error='Unable to request diagnostics. Retry when the connection is available.')
        return page(request, error=str(exc) if isinstance(exc, ModelSourceError) else 'Unable to apply the action. Reload and retry.')
