"""Serve desktop setup, status and downloads using database settings and gateway status.

The setup route records admin-approved changes. Download only reads configuration
and packaged binaries to build a workstation-specific extension.
"""
from shared.audit_operations import call as audit_call
import asyncio
import logging
import os
from datetime import datetime, timezone
from urllib.parse import urlsplit
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.encoders import jsonable_encoder
from fastapi.templating import Jinja2Templates
from shared.direct_mcp import DirectMcpStore, origin
from shared.local_claude import LocalClaudeStore, LocalChatgptStore, local_integrations
from shared.model_sources import ModelSourceError
from shared.source_documents import SourceDocumentSettings, https_origin
from shared.ingress import public_urls
from shared.ingress_client import call as ingress_call
from shared.desktop_bundle import workstation_address
from console.direct_mcp import access_status, native_request
from console.services.oidc_auth_service import OidcAuthError
from console.services.identity_bootstrap_service import IdentityBootstrapError

router = APIRouter()
templates = Jinja2Templates(directory='console/templates')
BASE = '/admin/chat-clients/local'
CHATGPT = '/admin/chat-clients/local-chatgpt'
logger = logging.getLogger(__name__)


def store_for(client):
    return LocalChatgptStore() if client == 'chatgpt' else LocalClaudeStore()


def client_for(request):
    return 'chatgpt' if request.url.path.startswith(CHATGPT) else 'claude'


@router.get(BASE + '/manage')
@router.post(BASE + '/manage')
@router.get(CHATGPT + '/manage')
@router.post(CHATGPT + '/manage')
async def manage(request: Request):
    client = client_for(request)
    base = CHATGPT if client == 'chatgpt' else BASE
    row, direct, error, message = None, {}, '', ''
    try:
        store = store_for(client)
        if request.method == 'POST':
            async with request.form(max_fields=8) as form:
                action = str(form.get('action', ''))
                await asyncio.to_thread(audit_call, request.state.audit_context, 'identity.settings', 'manage', lambda: store.manage(action, str(form.get('installation_id', '')), int(form.get('revision', '0'))), recovery=action in {'revoke', 'disable', 'remove'})
            if action == 'remove':
                return RedirectResponse('/admin/chat-clients?local_removed=' + client, status_code=303)
            message = {'revoke': 'Access revocation saved. Native is applying it; this client will need to sign in again.',
                       'disable': 'Connection disabled in settings. Native is applying the change.',
                       'enable': 'Connection enabled in settings. Native is applying the change; sign in again from the desktop client.'}[action]
        row = await asyncio.to_thread(store.get)
        direct = await asyncio.to_thread(DirectMcpStore().get)
    except (ValueError, ModelSourceError) as exc:
        error = str(exc)
    except (OSError, KeyError):
        error = 'Connection management is unavailable. Reload and retry.'
    integrations = local_integrations(direct.get('clients', []), client)
    return templates.TemplateResponse(request=request, name='admin/local_connection_manage.html',
        context=dict(client=client, base=base, row=row, direct=direct, error=error, message=message,
                     enabled=bool(integrations) and any(item['enabled'] for item in integrations)),
        headers={'Cache-Control': 'no-store'})


def snapshot(client='claude'):
    """Read wizard state for one desktop client and check its published HTTPS endpoint."""
    direct = DirectMcpStore().get()
    row = store_for(client).get()
    try:
        active = ingress_call('status').get('active')
    except FileNotFoundError:
        # Windows container installs publish the gateway address without a control socket.
        server_address = https_origin(os.environ.get('CONSOLE_PUBLIC_URL', ''))
    else:
        if not active:
            raise ValueError('Complete server HTTPS setup before connecting a local desktop client.')
        server_address = public_urls(active)['CONSOLE_PUBLIC_URL']
    runtime_address = origin()
    address_ready = workstation_address(server_address) and server_address == runtime_address
    address_issue = ('The saved HTTPS address points to this computer, not the RokoRAG server. Change the server address in HTTPS and certificates.'
                     if not workstation_address(server_address) else
                     'The active HTTPS address and Direct MCP settings do not match. Redeploy the server or reapply HTTPS settings before downloading.'
                     if server_address != runtime_address else '')
    endpoint = server_address + '/mcp'
    valid = bool(address_ready and row and row['revision'] == direct['revision'] and row['endpoint'] == endpoint)
    ready = bool(address_ready and direct['enabled'] and direct['ready'])
    events = row['events'] if valid else {}
    return dict(row=row, endpoint=endpoint, server_address=server_address,
        server_host=urlsplit(server_address).hostname, address_ready=address_ready,
        address_issue=address_issue, direct=direct, access=access_status(direct),
        valid=valid, ready=ready, events=events, phase=row['phase'] if valid else 1,
        citations=SourceDocumentSettings().get()['enabled'],
        supported=os.environ.get('MCP_IDENTITY_MODE') == 'native_single_user',
        checked_at=datetime.now(timezone.utc).isoformat())


@router.get(BASE + '/status')
@router.get(CHATGPT + '/status')
async def status(request: Request):
    try:
        state = await asyncio.to_thread(snapshot, client_for(request))
        return JSONResponse(jsonable_encoder(state), headers={'Cache-Control': 'no-store'})
    except (ValueError, OSError, ModelSourceError):
        return JSONResponse({'error': 'Status unavailable. Check server connectivity and retry.'}, status_code=503)


@router.get(BASE + '/download/{architecture}')
@router.get(CHATGPT + '/download/{architecture}')
async def download(request: Request, architecture: str):
    from shared.desktop_bundle import ExtensionAssetsError, bundle, chatgpt_bundle, chatgpt_archive_folder, validate_assets
    message = ''
    status_code = 409
    try:
        client = client_for(request)
        state = await asyncio.to_thread(snapshot, client)
        first_download = client == 'claude' and state['row'] is None
        if architecture not in {'amd64', 'arm64'}:
            message = 'Choose the Windows x64 or ARM64 extension from local setup.'
        elif not state['supported']:
            message = 'The local extension requires Single Windows user identity mode.'
        elif not state.get('address_ready', True):
            message = state.get('address_issue') or 'Check the RokoRAG server address in local setup.'
        elif not first_download and not state['direct']['enabled']:
            message = 'Enable direct HTTPS access in local setup, then retry the download.'
        elif not first_download and not state['valid']:
            message = 'The HTTPS address or local setup changed. Return to local setup and start it again.'
        if message:
            return templates.TemplateResponse(request=request,
                name='admin/local_claude_download_error.html', context={'message': message, 'base': CHATGPT if client == 'chatgpt' else BASE},
                status_code=status_code, headers={'Cache-Control': 'no-store'})
        builder = chatgpt_bundle if client == 'chatgpt' else bundle
        installation_id = LocalClaudeStore.initial_package_id(state['endpoint']) if first_download else state['row']['installation_id']
        data = await asyncio.to_thread(builder, installation_id, state['endpoint'], architecture)
        filename = chatgpt_archive_folder(validate_assets(), architecture) + '.zip' if client == 'chatgpt' else f'rokorag-local-windows-{architecture}.mcpb'
        return Response(data, media_type='application/octet-stream', headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'Cache-Control': 'no-store'})
    except ExtensionAssetsError:
        logger.exception('Desktop extension assets unavailable for %s', architecture)
        message = 'This Console image is missing or has invalid Windows extension files. Rebuild and redeploy the server release.'
        status_code = 503
    except ValueError:
        logger.exception('Desktop extension configuration invalid for %s', architecture)
        message = 'The local HTTPS setup changed or is invalid. Return to local setup and check the server address.'
    except (OSError, ModelSourceError):
        logger.exception('Desktop extension download failed for %s', architecture)
        message = 'The server could not prepare the extension download. Check Console logs and retry.'
        status_code = 503
    return templates.TemplateResponse(request=request,
        name='admin/local_claude_download_error.html', context={'message': message, 'base': CHATGPT if client_for(request) == 'chatgpt' else BASE},
        status_code=status_code, headers={'Cache-Control': 'no-store'})


@router.get(BASE)
@router.post(BASE)
@router.get(CHATGPT)
@router.post(CHATGPT)
async def setup(request: Request):
    error = ''
    error_action = ''
    state = {}
    client = client_for(request)
    base = CHATGPT if client == 'chatgpt' else BASE
    name = request.query_params.get('name', ('ChatGPT' if client == 'chatgpt' else 'Claude') + ' - Local Windows')[:120]
    try:
        state = await asyncio.to_thread(snapshot, client)
        if request.method == 'POST':
            async with request.form(max_fields=8) as submitted:
                form = dict(submitted)
            error_action = str(form.get('action', ''))
            name = str(form.get('name', name)).strip()
            if not state['supported']:
                raise ValueError('This local wizard currently supports Single Windows user mode on Windows only.')
            if not state.get('address_ready', True):
                raise ValueError(state.get('address_issue') or 'Check the RokoRAG server address before continuing.')
            store = store_for(client)
            action = form.get('action')
            if action == 'prepare':
                if int(form['revision']) != state['direct']['revision']:
                    raise ValueError('Settings changed. Reload setup before saving.')
                clients = list(state['direct']['clients'])
                callback = 'http://127.0.0.1:1/rokorag/' + client + '/callback'
                if not any(callback in item['redirectUris'] for item in clients):
                    from uuid import uuid4
                    clients.append(dict(id=uuid4().hex, generation=uuid4().hex,
                        name=('Claude' if client == 'claude' else 'ChatGPT') + ' Local', enabled=True,
                        redirectUris=[callback], allowVariableLoopbackPort=True, entraClientId=''))
                if not state['direct']['enabled'] or clients != state['direct']['clients']:
                    await asyncio.to_thread(audit_call, request.state.audit_context, 'configuration.change', 'setup', lambda: DirectMcpStore().save(True, clients, int(form['revision'])))
                    state = await asyncio.to_thread(snapshot, client)
                await asyncio.to_thread(audit_call, request.state.audit_context, 'configuration.change', 'setup', lambda: store.ensure(name, state['direct']['revision'], state['endpoint']))
            else:
                row = state['row']
                if not state['ready'] or not state['valid'] or str(row['attempt']) != form.get('attempt'):
                    raise ValueError('Access or configuration changed. Return to step 1 and check HTTPS access.')
                if action == 'verify' and row['phase'] in (1, 2):
                    from console.personal_login import authorization_service
                    await asyncio.to_thread(authorization_service, 'direct', state['server_address'])
                    await asyncio.to_thread(audit_call, request.state.audit_context, 'configuration.change', 'setup', lambda: store.transition(row, 3))
                elif action == 'restart':
                    await asyncio.to_thread(audit_call, request.state.audit_context, 'configuration.change', 'setup', lambda: store.restart(row))
                elif action == 'confirm' and row['phase'] == 3:
                    activity = row['events'].get('activity')
                    if not activity or activity['id'] != form.get('activity') or form.get('confirm') != 'on':
                        raise ValueError('Wait for a successful local request and confirm it was your test.')
                    await asyncio.to_thread(audit_call, request.state.audit_context, 'configuration.change', 'setup', lambda: store.transition(row, 4, subject=activity['subject']))
                elif action == 'complete' and row['phase'] == 4:
                    if not row['events'].get('search') or (state['citations'] and
                            (form.get('confirm') != 'on' or (client == 'chatgpt' and not row['events'].get('document')))):
                        raise ValueError('Complete the search test and, when enabled, confirm the citation opened.')
                    await asyncio.to_thread(audit_call, request.state.audit_context, 'configuration.change', 'setup', lambda: store.transition(row, 4, complete=True, citations_skipped=not state['citations']))
                else:
                    raise ValueError('This step is not available. Reload setup and try again.')
            return RedirectResponse(base, status_code=303)
    except (ValueError, KeyError) as exc:
        error = str(exc)
    except (OSError, ModelSourceError, OidcAuthError, IdentityBootstrapError):
        error = 'Local sign-in setup is unavailable. Check identity configuration and server connectivity, then retry.'
    return templates.TemplateResponse(request=request, name='admin/local_claude.html',
        context=dict(**state, error=error, error_action=error_action, name=name, client=client, base=base), headers={'Cache-Control': 'no-store'})
