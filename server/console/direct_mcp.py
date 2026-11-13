from shared.audit_operations import call as audit_call
"""Administrator controls for direct MCP access, separate from tunnel clients."""
import asyncio
from copy import deepcopy
import os
from uuid import uuid4
from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates
from fastapi.responses import JSONResponse
from shared.direct_mcp import DirectMcpStore, origin
from shared.model_sources import ModelSourceError

router = APIRouter()
templates = Jinja2Templates(directory='console/templates')


def access_status(state):
    if not state.get('enabled'):
        return dict(title='Disabled', detail='Direct HTTPS clients cannot connect.', ready=False, pending=False)
    if state.get('ready'):
        return dict(title='Enabled', detail='Native has applied these settings. Clients can use the MCP URL below.', ready=True, pending=False)
    if state.get('runtime_message'):
        return dict(title='Unable to confirm access', detail=state['runtime_message'], ready=False, pending=True)
    heartbeat = state.get('runtime_heartbeat')
    import time
    if heartbeat and time.time() - heartbeat.timestamp() >= 45:
        return dict(title='Unable to confirm access', detail='Native has stopped reporting status. Check that the Windows Native app is running and reachable. Use matching Native and Docker versions.', ready=False, pending=True)
    return dict(title='Applying changes', detail='Settings are saved. The Windows Native app normally applies them within 30–60 seconds. If this continues, check Native connectivity and update both apps.', ready=False, pending=True)


@router.get('/admin/chat-clients/direct/status')
async def status(request: Request):
    try:
        result = access_status(await asyncio.to_thread(DirectMcpStore().get))
    except (OSError, ModelSourceError, ValueError, KeyError):
        result = dict(title='Unable to confirm access', detail='Status is unavailable. Check server connectivity and try Refresh status.', ready=False, pending=True)
    return JSONResponse(result, headers={'Cache-Control': 'no-store'})


async def native_request(request, route, payload):
    from console.chat_clients import _post_chat
    return await asyncio.to_thread(_post_chat, os.environ.get('ROKORAG_URL', 'http://rokorag:8000').rstrip('/') + route,
        payload, {'X-RokoRAG-Console-Session': request.cookies.get('rokorag_console_session', ''),
        'X-RokoRAG-Console-CSRF': request.headers.get('x-csrf-token', '') or getattr(request.state, 'csrf_token', '')}, limit=32768)


@router.get('/admin/chat-clients/direct')
@router.post('/admin/chat-clients/direct')
async def direct_settings(request: Request):
    # Console middleware enforces the selected identity mode, administrator role
    # and CSRF policy.
    error, message, state, endpoint = '', '', {}, ''
    draft = None
    identity_mode = os.environ.get('MCP_IDENTITY_MODE', '')
    connections, connection_error, legacy = [], '', False
    operation = 'load'
    try:
        form = {}
        if request.method == 'POST':
            async with request.form(max_fields=12) as submitted:
                form = dict(submitted)
            if form.get('action') in {'toggle', 'save-client'}:
                draft = {key: str(form.get(key, '')) for key in
                         ('action', 'client_id', 'name', 'callbacks', 'entraClientId', 'enabled', 'variablePort')}
            elif form.get('action') == 'rename-connection':
                draft = {key: str(form.get(key, '')) for key in ('action', 'connection_id', 'name')}
        operation = 'endpoint'
        endpoint = origin() + '/mcp'
        operation = 'load'
        store = DirectMcpStore()
        state = await asyncio.to_thread(store.get)
        if request.method == 'POST':
            if form:
                action = form.get('action')
                if action in {'rename-connection', 'revoke-connection'}:
                    operation = 'connections'
                    if identity_mode != 'native_single_user':
                        raise ValueError('Connection approvals are available only in Single Windows user mode.')
                    status_code, result = await native_request(request, '/api/v1/chat/direct/connections',
                        dict(operation='rename' if action == 'rename-connection' else 'revoke',
                             id=str(form.get('connection_id', '')), name=str(form.get('name', '')).strip() if action == 'rename-connection' else None))
                    if status_code != 200 or result.get('changed') is not True:
                        raise ValueError('The connection was not changed. Check Native connectivity, refresh the page, and retry.')
                    message = 'Connection renamed.' if action == 'rename-connection' else 'Access revoked for this connection. Other connections are unchanged.'
                    draft = None
                else:
                    operation = 'save'
                    enabled, clients = state['enabled'], deepcopy(state['clients'])
                    if action == 'toggle':
                        enabled = form.get('enabled') == 'on'
                    elif action in {'save-client', 'remove-client'}:
                        client_id = str(form.get('client_id', ''))
                        existing = next((c for c in clients if c['id'] == client_id), None)
                        if client_id and existing is None:
                            raise ValueError('Client no longer exists. Refresh the page.')
                        clients = [c for c in clients if c['id'] != client_id]
                        if action == 'save-client':
                            clients.append(dict(id=client_id or uuid4().hex, generation=uuid4().hex,
                                name=str(form.get('name', '')), enabled=form.get('enabled') == 'on',
                                entraClientId=str(form.get('entraClientId', '')).strip(),
                                allowVariableLoopbackPort=form.get('variablePort') == 'on',
                                redirectUris=[u.strip() for u in str(form.get('callbacks', '')).splitlines() if u.strip()]))
                    else:
                        raise ValueError('Unknown action.')
                    await asyncio.to_thread(audit_call, request.state.audit_context, 'configuration.change', 'direct_settings', lambda: store.save(enabled, clients, int(form.get('revision', '0'))), recovery=not enabled or action == 'remove-client')
                    draft = None
                    message = 'Saved. Native is applying the changes; status updates automatically.'
                operation = 'load'
                state = await asyncio.to_thread(store.get)
    except ValueError as exception:
        error = ('Direct HTTPS access requires server HTTPS configuration and MCP enabled. Complete server setup, then reload this page.'
                 if operation == 'endpoint' else str(exception))
    except (OSError, ModelSourceError, KeyError):
        error = {'load': 'Unable to load direct-access settings. Check database availability and that server setup completed, then reload this page.',
                 'save': 'Settings could not be saved. Check database availability, then retry. Your entries are shown below.',
                 'connections': 'Connection management could not reach Native. No change is confirmed; retry when Native is available.',
                 'endpoint': 'Direct HTTPS configuration is unavailable. Complete server setup, then reload this page.'}[operation]
    clients = list(state.get('clients', [])) + [None]
    if draft and draft['action'] == 'save-client':
        pending = dict(id=draft['client_id'], name=draft['name'], redirectUris=draft['callbacks'].splitlines(),
                       entraClientId=draft['entraClientId'], enabled=draft['enabled'] == 'on',
                       allowVariableLoopbackPort=draft['variablePort'] == 'on', unsaved=True)
        clients = [pending if (c and c['id'] == pending['id']) or (c is None and not pending['id']) else c for c in clients]
    if state and state.get('enabled') and identity_mode == 'native_single_user':
        try:
            status_code, result = await native_request(request, '/api/v1/chat/direct/connections', {'operation': 'list'})
            if status_code != 200 or not isinstance(result.get('connections'), list):
                raise ValueError()
            connections, legacy = result['connections'], result.get('legacyApproval') is True
            if draft and draft['action'] == 'rename-connection':
                connections = [dict(c, name=draft['name'], unsaved=True) if c['id'] == draft['connection_id'] else c for c in connections]
        except (ValueError, OSError):
            connection_error = 'Authorized connections could not be loaded. Check that direct access is enabled and Native is reachable. If you just updated Docker, update Native too, then reload this page.'
    elif state and identity_mode == 'native_single_user':
        connection_error = 'Direct access is disabled. Existing connections cannot access MCP. Enable access to load and manage individual connections.'
    return templates.TemplateResponse(request=request, name='admin/direct_mcp.html',
        context=dict(state=state, endpoint=endpoint, error=error, message=message, draft=draft, clients=clients,
                     access=access_status(state), identity_mode=identity_mode, connections=connections,
                     connection_error=connection_error, legacy=legacy),
        headers={'Cache-Control': 'no-store'})
