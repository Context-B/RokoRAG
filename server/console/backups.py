"""Administrator controls for optional local encrypted backup exports."""
import asyncio
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates
from console.ingress import secure_management
from shared.export_client import call

router = APIRouter()
templates = Jinja2Templates(directory='console/templates')


def administrator(request):
    return bool(getattr(getattr(request.state, 'principal', None), 'is_pipeline_administrator', False))


@router.get('/services/backups')
@router.post('/services/backups')
async def open_backups(request: Request):
    if not administrator(request):
        return PlainTextResponse('Administrator sign-in required.', status_code=403)
    state, error, message = {}, '', ''
    submitted_policy = None
    confirmed = False
    try:
        if request.method == 'POST':
            if not secure_management(request):
                return PlainTextResponse('Use managed HTTPS to configure backup exports.', status_code=403)
            async with request.form(max_fields=24, max_files=0) as form:
                action = str(form.get('action', ''))
                payload = {}
                if action == 'configure':
                    confirmed = form.get('confirm') == 'on'
                    if form.get('confirm') != 'on':
                        raise ValueError('Confirm the retention policy and separate recovery-key requirements.')
                    payload = {key: str(form.get(key, '')) for key in
                        ('recipient', 'hour', 'retention', 'keep', 'reserve_gib', 'reserve_percent')}
                    payload.update(enabled=form.get('enabled') == 'on', space_rollover=form.get('space_rollover') == 'on')
                    submitted_policy = payload
                elif action == 'smtp':
                    payload = {key: str(form.get(key, '')) for key in
                        ('host', 'port', 'mode', 'username', 'password', 'sender', 'recipients')}
                elif action == 'cancel-backup':
                    payload = {'job_id': str(form.get('job_id', ''))}
                elif action == 'cancel-delivery':
                    if form.get('confirm') != 'on':
                        raise ValueError('Confirm deletion of the pending local package.')
                elif action not in {'backup', 'disable', 'test-notification'}:
                    raise ValueError('Unknown export action.')
                await asyncio.to_thread(call, action, payload, audit_context=request.state.audit_context)
                submitted_policy = None
                message = 'Backup settings saved.' if action == 'configure' else 'Request accepted. Refresh status to follow progress.'
                if action == 'backup':
                    message = 'Backup queued. Progress updates automatically below.'
                elif action == 'cancel-backup':
                    message = 'Cancellation requested. Waiting for the backup worker to stop and clean up.'
        state = await asyncio.to_thread(call, 'status')
    except (ValueError, OSError):
        error = 'The request was not confirmed and may have completed. Inspect backup settings and active jobs before retrying. Check the export host service and Native audit recording.'
        try:
            state = await asyncio.to_thread(call, 'status')
        except (ValueError, OSError):
            pass
    return templates.TemplateResponse(request=request, name='admin/backup_exports.html',
        context=dict(state=state, policy=submitted_policy or state.get('policy', {}), error=error, message=message,
                     confirmed=confirmed or bool(state.get('policy', {}).get('recipient')),
                     unsaved=submitted_policy is not None,
                     secure=secure_management(request)), headers={'Cache-Control': 'no-store'})


@router.get('/services/backups/status')
async def backup_status(request: Request):
    if not administrator(request):
        return PlainTextResponse('Administrator sign-in required.', status_code=403)
    try:
        result = await asyncio.to_thread(call, 'status')
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})
    except (ValueError, OSError):
        return JSONResponse(dict(state='Monitoring unavailable', protected=False), status_code=503)


@router.post('/services/backups/key')
@router.post('/services/backups/key/verify')
async def unavailable():
    return PlainTextResponse('Recovery-kit delivery is not yet implemented.', status_code=503)


def authorize(request):
    return PlainTextResponse('Databasus has been retired.', status_code=503)
