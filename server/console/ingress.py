"""Administrator-facing HTTPS management; host service holds private material."""
import asyncio
import base64
import hmac
from pathlib import Path
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from fastapi.templating import Jinja2Templates
from shared.ingress_client import call
from shared.public_urls import URL_LABELS
from shared.audit_operations import operation

router = APIRouter()
templates = Jinja2Templates(directory='console/templates')


def secure_management(request):
    # A proof inserted only by the HTTPS gateway or loopback bootstrap proxy.
    # X-Forwarded-Proto supplied by a caller is not evidence of secure transport.
    try:
        proof = Path('/run/rokorag-ingress/bootstrap').read_text().strip()
        return bool(proof) and hmac.compare_digest(proof, request.headers.get('x-rokorag-https-bootstrap', ''))
    except OSError:
        return False


@router.get('/admin/https')
@router.post('/admin/https')
async def https_settings(request: Request):
    principal = getattr(request.state, 'principal', None)
    if not principal or not principal.is_pipeline_administrator:
        return PlainTextResponse('Administrator sign-in is required. Use the host CLI before identity setup.', status_code=403)
    error, message, state = '', '', {}
    try:
        if request.method == 'POST':
            if not secure_management(request):
                return PlainTextResponse('Use HTTPS or the host CLI to change certificate settings.', status_code=403)
            async with request.form(max_files=4, max_fields=15, max_part_size=2 * 1024 * 1024) as form:
                action = str(form.get('action', ''))
                if action not in {'configure', 'validate', 'apply'}:
                    raise ValueError('Unknown HTTPS action.')
                if action == 'apply' and form.get('confirm') != 'on':
                    raise ValueError('Confirm the address change and possible sign-in interruption.')
                payload = {}
                if action == 'configure':
                    payload['profile'] = dict(version=1, hostname=str(form.get('hostname', '')),
                        mode=str(form.get('mode', 'manual')), challenge=str(form.get('challenge', 'http')),
                        email=str(form.get('email', '')), staging=form.get('staging') == 'on')
                    if payload['profile']['mode'] == 'generated':
                        payload['profile']['validity_days'] = int(form.get('validity_days', '365'))
                        payload['replace_ca'] = form.get('replace_ca') == 'on'
                    payload['format'] = str(form.get('format', 'pem'))
                    payload['password'] = str(form.get('password', ''))
                    payload['dns_token'] = base64.b64encode(str(form.get('dns_token', '')).encode()).decode()
                    for name in ('certificate', 'key', 'trust'):
                        upload = form.get(name)
                        if upload and hasattr(upload, 'read') and upload.filename:
                            data = await upload.read(2 * 1024 * 1024 + 1)
                            if len(data) > 2 * 1024 * 1024:
                                raise ValueError('Each certificate upload must be at most 2 MiB.')
                            payload[name] = base64.b64encode(data).decode()
                async with operation(request.state.audit_context, 'https.settings', action):
                    await asyncio.to_thread(call, action, payload)
                message = 'Configuration saved.' if action == 'configure' else 'Operation started. Refresh status to follow progress.'
        state = await asyncio.to_thread(call, 'status')
    except (ValueError, OSError) as exception:
        error = str(exception) if isinstance(exception, ValueError) else 'HTTPS management is unavailable. Check the host ingress service or use the CLI.'
    return templates.TemplateResponse(request=request, name='admin/https.html', context=dict(
        state=state, profile=state.get('pending') or state.get('active') or {}, error=error, message=message,
        secure=secure_management(request), url_labels=URL_LABELS))
