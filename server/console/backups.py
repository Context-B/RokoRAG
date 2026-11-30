"""Serve the Console's optional encrypted backup workflow.

open_backups renders and saves policy, backup_tree browses through Native, and
backup_status reports jobs. Mutations contact the host exporter or, on Windows,
update PostgreSQL configuration and the private WSL job store.
"""
import asyncio
import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates
from console.ingress import secure_management
from shared.export_client import call
from console.services.windows_export_service import windows_runtime, dispatch
from console.services.watched_folder_service import AvailableSourceFolder
from app.services.native_file_service import NativeFileService
from app.services.native_storage_service import NativeStorageError, NativeStorageService
from shared.native_audit import NativeAuditError

router = APIRouter()
templates = Jinja2Templates(directory='console/templates')


def administrator(request):
    """Return whether the verified Console principal has the backup management role."""
    return bool(getattr(getattr(request.state, 'principal', None), 'is_pipeline_administrator', False))


@router.get('/services/backups')
@router.post('/services/backups')
async def open_backups(request: Request):
    """Render HTML for a GET or apply one confirmed HTTPS form action for a POST."""
    if not administrator(request):
        return PlainTextResponse('Administrator sign-in required.', status_code=403)
    state, error, message = {}, '', ''
    submitted_policy = None
    confirmed = False
    windows = windows_runtime()
    command = dispatch if windows else call
    sources = []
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
                    if windows:
                        payload.update(source_id=str(form.get('source_id', '')), folder_path=str(form.get('folder_path', '')))
                    submitted_policy = payload
                elif action == 'smtp':
                    payload = {key: str(form.get(key, '')) for key in
                        ('host', 'port', 'mode', 'username', 'password', 'sender', 'recipients')}
                elif action == 'cancel-backup':
                    payload = {'job_id': str(form.get('job_id', ''))}
                elif action == 'cancel-delivery':
                    if windows:
                        payload['job_id'] = str(form.get('job_id', ''))
                    if form.get('confirm') != 'on':
                        raise ValueError('Confirm deletion of the pending local package.')
                elif windows and action == 'retry-delivery':
                    payload['job_id'] = str(form.get('job_id', ''))
                elif action not in {'backup', 'disable', 'test-notification'}:
                    raise ValueError('Unknown export action.')
                await asyncio.to_thread(command, action, payload, audit_context=request.state.audit_context)
                submitted_policy = None
                message = 'Backup settings saved.' if action == 'configure' else 'Request accepted. Refresh status to follow progress.'
                if action == 'backup':
                    message = 'Backup queued. Progress updates automatically below.'
                elif action == 'cancel-backup':
                    message = 'Cancellation requested. Waiting for the backup worker to stop and clean up.'
        state = await asyncio.to_thread(command, 'status')
    except (ValueError, OSError, psycopg.Error, NativeAuditError) as exc:
        error = str(exc) if windows and isinstance(exc, ValueError) else 'The request was not confirmed and may have completed. Inspect backup settings and active jobs before retrying. Check the export host service and Native audit recording.'
        try:
            state = await asyncio.to_thread(command, 'status')
        except (ValueError, OSError, psycopg.Error):
            pass
    if windows:
        try:
            sources = await asyncio.to_thread(NativeStorageService().list_sources)
        except NativeStorageError as exc:
            error = error or str(exc)
    return templates.TemplateResponse(request=request, name='admin/backup_exports.html',
        context=dict(state=state, windows=windows, sources=sources, policy=submitted_policy or state.get('policy', {}), error=error, message=message,
                     confirmed=confirmed or bool(state.get('policy', {}).get('recipient')),
                     unsaved=submitted_policy is not None,
                     secure=secure_management(request)), headers={'Cache-Control': 'no-store'})


@router.get('/services/backups/status')
async def backup_status(request: Request):
    """Return the current saved configuration and job readiness as uncached JSON."""
    if not administrator(request):
        return PlainTextResponse('Administrator sign-in required.', status_code=403)
    try:
        result = await asyncio.to_thread(dispatch if windows_runtime() else call, 'status')
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})
    except (ValueError, OSError, psycopg.Error):
        return JSONResponse(dict(state='Monitoring unavailable', protected=False), status_code=503)


@router.get('/services/backups/tree')
def backup_tree(request: Request, source_id: str, parent: str = ''):
    """Render one level of the existing Native folder tree for a pipeline administrator."""
    if not administrator(request) or not windows_runtime():
        return PlainTextResponse('Administrator sign-in required.', status_code=403)
    try:
        entries = NativeFileService().children(source_id, parent or '.', folders_only=True)['entries']
        folders = [AvailableSourceFolder(entry['relativePath'], entry['relativePath']) for entry in entries]
        error = ''
    except (NativeStorageError, ValueError) as exc:
        folders, error = [], str(exc)
    return templates.TemplateResponse(request=request, name='admin/partials/backup_folder_tree.html',
        context=dict(source_id=source_id, parent=parent, folders=folders, error=error,
                     tree_url='/services/backups/tree'))


@router.post('/services/backups/key')
@router.post('/services/backups/key/verify')
async def unavailable():
    return PlainTextResponse('Recovery-kit delivery is not yet implemented.', status_code=503)


def authorize(request):
    return PlainTextResponse('Databasus has been retired.', status_code=503)
