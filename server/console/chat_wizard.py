"""Render remote chat setup and verify progress against the current attempt.

install registers wizard routes that read and update setup state in PostgreSQL.
Public address and sign-in checks also consult the configured identity services.
"""
import asyncio
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.encoders import jsonable_encoder
from fastapi.templating import Jinja2Templates
from shared.chat_setup import SetupStore, allowed_step, tunnel_ready, connection_verified
from shared.model_sources import ModelSourceError
from console.personal_login import remote_login_status

templates = Jinja2Templates(directory='console/templates')
STEPS = ['Connect Cloudflare tunnel', 'Configure and verify the Cloudflare route', 'Connect or verify Claude', 'Test search and document links']
CLOUDFLARE_PATH_FILTER = (r'^/(mcp|oauth/(authorize|register|token)|\.well-known/'
    r'(oauth-authorization-server|openid-configuration|oauth-protected-resource(/mcp)?|rokorag-setup/[0-9a-fA-F-]{36})'
    r'|d/[0-9a-fA-F-]{36}|documents/(login|callback|approval|session|logout)'
    r'|personal/(authorize|callback|document)|identity/(realms/rokorag/.*|resources/.*))$')
STEP_NAMES = {'connection': 1, 'manage': 1, 'route': 2, 'finalize': 2, 'authorize': 3, 'test': 4}


def render(request, editing, error='', message='', step=None):
    store = SetupStore() if editing.get('id') else None
    try:
        row = store.get(editing['id']) if store else editing
        setup = store.get_setup(row) if store and row and row.get('revision') else None
    except ModelSourceError:
        row, setup = editing, None
        error = 'Unable to load current verification. Check database connectivity and retry. Your non-secret entries are retained.'
    if not row:
        return RedirectResponse('/admin/chat-clients', status_code=303)
    row = dict(row)
    row.setdefault('provider', editing.get('provider', 'claude'))
    resume = 2 if tunnel_ready(row) and not setup else allowed_step(row, setup)
    requested = STEP_NAMES.get(step or request.query_params.get('step', ''), resume)
    current = min(requested, allowed_step(row, setup))
    login = remote_login_status(row['provider']) if current == 3 else {'ready': True, 'message': '', 'url': ''}
    # Failed submissions retain non-secret entries without presenting them as saved.
    draft = editing if error else row
    return templates.TemplateResponse(request=request, name='admin/chat_wizard.html', context={
        'client': row, 'draft': draft, 'setup': setup,
        'steps': STEPS[:2] + [('Connect or verify ChatGPT' if row['provider'] == 'openai' else STEPS[2])] + STEPS[3:], 'step': current,
        'client_label': 'ChatGPT' if row['provider'] == 'openai' else 'Claude',
        'service_address': 'mcp:8025' if row['provider'] == 'openai' else 'mcp-claude:8025',
        'error': error, 'message': message, 'login': login, 'maximum': allowed_step(row, setup), 'route_filter': CLOUDFLARE_PATH_FILTER}, headers={'Cache-Control': 'no-store'})


def evidence(row, setup, step=None):
    """Return the live checklist, next action and completion eligibility for the current revision."""
    if setup and setup['revision'] != row['revision']:
        setup = None
    maximum = allowed_step(row, setup)
    step = step if step in (1, 2, 3, 4) else maximum
    all_events = (setup or {}).get('events', {})
    events, checks = {}, []
    status = 'pending'
    if step == 1:
        checks = [{'label': 'Tunnel settings saved', 'ok': True},
                  {'label': 'Authenticated Cloudflare tunnel connection', 'ok': tunnel_ready(row)}]
        status = 'verified' if tunnel_ready(row) else 'failed' if row.get('state') == 'failed' else 'pending'
        if not row.get('enabled'):
            checks.append({'label': 'Connection disabled. Enable it to verify.', 'ok': False})
        elif not row.get('manager_current'):
            checks.append({'label': 'Waiting for the tunnel manager to report.', 'ok': False})
    elif step == 2:
        checks = [{'label': 'Native applied public address' if row.get('runtime_ready') else
                   (row.get('runtime_message') or 'Waiting for Native to apply the saved public address'),
                   'ok': bool(row.get('runtime_ready'))}]
        checks += (setup or {}).get('checks') or [
            {'label': label + ' - not yet verified', 'ok': False} for label in
            ('Public DNS', 'HTTPS and route to this RokoRAG installation',
             'OAuth protected-resource discovery', 'OAuth authorization-server discovery')]
        status = (setup or {}).get('status', 'pending')
        if status == 'complete':
            status = 'verified'
        if not row.get('runtime_ready'):
            status = 'pending'
    else:
        keys = ('discovery', 'register', 'authorize', 'approval', 'token', 'activity_confirmed', 'oauth_error', 'registration_error', 'discovery_error') if step == 3 else ('search', 'source', 'document')
        events = {key: value for key, value in all_events.items() if key in keys}
        required = [] if step == 3 else [
            ('search', 'Search completed'), ('source', 'Original-document link returned'), ('document', 'Document delivered')]
        checks = [{'label': label, 'ok': bool(all_events.get(key)), 'at': all_events.get(key, {}).get('at')} for key, label in required]
        if step == 3:
            checks = [{'label': ('ChatGPT' if row['provider'] == 'openai' else 'Claude') + ' authorization or confirmed authenticated request', 'ok': connection_verified(setup)}]
        status = 'verified' if all(check['ok'] for check in checks) else 'failed' if 'oauth_error' in events else 'pending'
        if step == 4 and (setup or {}).get('status') == 'complete':
            status = 'complete'
    prerequisite = '' if step <= maximum else 'A prerequisite is no longer verified. Return to the earlier step to check it.'
    detail = row.get('message', '') if step == 1 else '\n'.join(
        ('Passed: ' if check['ok'] else 'Not yet verified: ') + check['label'] +
        (' (' + str(check['at']) + ')' if check.get('at') else '') for check in checks)
    next_action = ''
    if step == 4:
        name = 'ChatGPT' if row['provider'] == 'openai' else 'Claude'
        next_action = (f'Ask {name} to search for a known indexed document using this connection. If you searched before this attempt, repeat the search.'
            if not all_events.get('search') else
            f'Search succeeded. Ask {name} for an original-document link from these results.' if not all_events.get('source') else
            f'Open the original-document link in {name}’s answer. Sign in to RokoRAG if prompted, then return here once the file opens.' if not all_events.get('document') else
            'Select Confirm and finish setup only if the expected original file opened correctly.')
        if all_events.get('activity'):
            next_action = 'A request from an unconfirmed connection was detected. Confirm this request before its search and document evidence can count.'
    candidate = all_events.get('activity') if step in (3, 4) and not prerequisite and (setup or {}).get('status') == 'verified' else None
    return {'maximum': maximum, 'step': step, 'checks': checks, 'events': events,
            'activity': {key: candidate[key] for key in ('id', 'operation', 'at')} if candidate else None,
            'status': status, 'prerequisite': prerequisite, 'message': detail,
            'next_action': prerequisite or next_action,
            'document_delivered': bool(all_events.get('document')) and maximum == 4,
            'confirmation_binding': all_events.get('activity_confirmed', {}).get('id') or all_events.get('token', {}).get('at', ''),
            'previous_attempt': step == 2 and status == 'failed',
            'checked_at': (setup or {}).get('updated_at'),
            'complete_allowed': (setup or {}).get('status') == 'verified' and maximum == 4 and all(key in all_events for key in ('search', 'source', 'document')),
            'attempt': str((setup or {}).get('attempt', ''))}


def install(router):
    @router.get('/admin/chat-clients/{client_id}/wizard/status')
    def status(client_id: str, step: int | None = None):
        try:
            store = SetupStore()
            row = store.get(client_id)
            if not row or row['provider'] not in {'claude', 'openai'} or row.get('credential_endpoint') != 'https://api.cloudflare.com':
                return JSONResponse({'error': 'Connection not found.'}, status_code=404)
            result = evidence(row, store.get_setup(row), step)
            if result['step'] == 3:
                login = remote_login_status(row['provider'])
                result['login_ready'] = login['ready']
            return JSONResponse(jsonable_encoder(result), headers={'Cache-Control': 'no-store'})
        except (ValueError, ModelSourceError):
            return JSONResponse({'error': 'Verification status unavailable. Retry when the server is reachable.'}, status_code=503)

    @router.post('/admin/chat-clients/{client_id}/wizard/{operation}')
    async def action(request: Request, client_id: str, operation: str):
        store = SetupStore()
        try:
            row = store.get(client_id)
            setup = store.get_setup(row) if row else None
        except (ValueError, ModelSourceError):
            return HTMLResponse('<p role="alert" data-wizard-save-error>Setup unavailable. Check database connectivity and retry. Your entries have not been submitted.</p>',
                                headers={'HX-Retarget': '#wizard-request-error', 'HX-Reswap': 'innerHTML', 'Cache-Control': 'no-store'})
        if not row or row['provider'] not in {'claude', 'openai'} or row.get('credential_endpoint') != 'https://api.cloudflare.com':
            return RedirectResponse('/admin/chat-clients', status_code=303)
        step = 'finalize'
        draft = dict(row)
        try:
            async with request.form() as form:
                if operation == 'address':
                    if not tunnel_ready(row):
                        raise ValueError('Cloudflare tunnel is not connected. Return to Connect tunnel and verify it first.')
                    origin = str(form.get('origin', '')).strip().rstrip('/')
                    draft['public_origin'] = origin
                    draft['address_confirmed'] = form.get('confirm') == 'on'
                    if origin != row.get('public_origin'):
                        if form.get('confirm') != 'on':
                            raise ValueError('Confirm the address change. Existing Claude connectors may need authorization again.')
                        store.finalize(client_id, origin)
                        row = store.get(client_id)
                    if not origin:
                        raise ValueError('Enter the public HTTPS address.')
                    if not setup or setup['revision'] != row['revision'] or setup['phase'] != 'address' or setup['status'] not in {'pending', 'checking'}:
                        store.begin(row, 'address')
                elif operation in ('authorize', 'track', 'activity'):
                    step = 'authorize'
                    if allowed_step(row, setup) < 3:
                        raise ValueError('Verify the public address before authorizing Claude.')
                    if operation == 'authorize':
                        from console.personal_login import ensure_public_identity
                        await asyncio.to_thread(ensure_public_identity, row['public_origin'], row['provider'])
                    if operation == 'track':
                        store.begin_authorization(row, resume=True)
                        return JSONResponse({'tracking': True}, headers={'Cache-Control': 'no-store'})
                    if operation == 'activity':
                        from uuid import UUID
                        attempt, event = str(UUID(str(form.get('attempt', '')))), str(UUID(str(form.get('event', ''))))
                        decision = form.get('decision')
                        if decision not in ('accept', 'reject') or not await asyncio.to_thread(store.decide_activity, row, attempt, event, decision == 'accept'):
                            return JSONResponse({'error': 'This request is no longer available. Check the current evidence and try again.'}, status_code=409)
                        return JSONResponse({'confirmed': decision == 'accept'}, headers={'Cache-Control': 'no-store'})
                    if not store.begin_authorization(row):
                        raise ValueError('Verification changed. Verify the address again.')
                elif operation == 'complete':
                    step = 'test'
                    current = evidence(row, setup, 4)
                    if not current['complete_allowed'] or form.get('confirm') != 'on':
                        raise ValueError('Verify search and document delivery, then confirm that the expected file opened.')
                    if form.get('attempt') != current['attempt'] or not store.complete(row, current['attempt']):
                        raise ValueError('Verification changed. Review the current results before finishing setup.')
                    return RedirectResponse('/admin/chat-clients', status_code=303)
                elif operation == 'browser-approve':
                    from console.browser_approval import approve
                    if allowed_step(row, setup) < 4:
                        raise ValueError('Verify the Claude connection before testing document access.')
                    message = await approve(request, form)
                    return JSONResponse({'approved': True, 'message': message}, headers={'Cache-Control': 'no-store'})
                else:
                    raise ValueError('Unknown setup action.')
        except (ValueError, ModelSourceError) as error:
            if operation in ('track', 'activity', 'browser-approve'):
                return JSONResponse({'error': str(error)}, status_code=409, headers={'Cache-Control': 'no-store'})
            return render(request, draft, error=str(error), step=step)
        return RedirectResponse(f'/admin/chat-clients/{client_id}/edit?step={step}', status_code=303)
