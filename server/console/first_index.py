"""Guide Console administrators from embedding setup through their first full index.

The router serves the installation's current step and accepts revision-checked
answers. It uses the existing provider, Native storage and indexing services;
submissions may download models, save configuration, or queue one indexing job.
"""
import asyncio
import os
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from console.services.bifrost_model_service import BifrostModelService
from console.services.embedding_profile_service import EmbeddingProfileService
from console.services.fastembed_model_service import FastEmbedModelService
from console.services.first_index_state import PIPELINE, StaleStep, advance, edit_state, pipeline_signature, read_state
from console.services.indexing_service import IndexingService, StorageSourceInput
from console.services.file_type_service import supported_include_patterns
from console.services.watched_folder_service import WatchedFolderService, WatchedFolderInput
from shared.audit_operations import call as audit_call
from shared.model_sources import ModelSourceStore

router = APIRouter()
templates = Jinja2Templates(directory='console/templates')
URL = '/admin/first-index'
DEFAULT_MODEL = 'BAAI/bge-small-en-v1.5'
TITLES = {
    'embedding': 'Where should embeddings be created?', 'provider': 'Add or choose a cloud provider',
    'model': 'Choose an embedding model', 'download': 'Download and verify your embedding model', 'docling': 'What should Docling extract?',
    'review': 'Confirm your indexing pipeline', 'location': 'Add your first location',
    'folder': 'Add your first watched folder', 'schedule': 'Would you like to schedule future syncs?',
    'index': 'Start your first full index',
}


def allowed(principal, step):
    """Return whether this administrator can configure the current installation step."""
    return principal.is_pipeline_administrator if step in PIPELINE else principal.is_indexing_administrator


def redirect(request, destination):
    """Navigate the whole browser for both HTMX submissions and ordinary page loads."""
    if request.headers.get('HX-Request') == 'true':
        return HTMLResponse('', headers={'HX-Redirect': destination, 'Cache-Control': 'no-store'})
    return RedirectResponse(destination, status_code=303)


def _models(provider):
    """List active embedding deployments belonging to the chosen provider UUID."""
    return [m for m in BifrostModelService.from_environment().list_models()
            if m.mode == 'embedding' and m.is_active and str(m.source_id) == provider]


def _context(step, choices):
    """Load only the resources needed to render one step, leaving credentials in Native."""
    api = IndexingService.from_environment()
    if step == 'review':
        return {'probe_attempt': uuid4()}
    if step == 'provider':
        return {'providers': ModelSourceStore().list_sources()}
    if step == 'download':
        return {'download': FastEmbedModelService.from_environment().download_status(choices['model'])}
    if step == 'model':
        if choices['route'] == 'local_fastembed':
            return {'models': FastEmbedModelService.from_environment().list_models()}
        return {'models': _models(choices['provider'])}
    if step == 'docling':
        return {'options': api.docling_parsing_options()}
    if step == 'location':
        return {'sources': api.storage_sources()}
    if step == 'folder':
        service = WatchedFolderService.from_environment()
        return {'folders': service.list_folders(choices['source']), 'patterns': supported_include_patterns()}
    return {}


@router.get(URL, response_class=HTMLResponse)
def page(request: Request, error: str = '', mode: str = ''):
    """Render the durable step or return a completed installation to the dashboard."""
    return _render(request, error, mode, {})


@router.get(URL + '/progress/{attempt}')
def probe_progress(attempt: UUID):
    """Return this attempt's last published stage, or null while it is starting."""
    from console.services.first_index_state import probe_stage
    return JSONResponse({'stage': probe_stage(attempt)}, headers={'Cache-Control': 'no-store'})


def _render(request, error, mode, draft):
    """Render one step with non-persistent form input after validation errors."""
    step, revision, choices = read_state()
    if draft and str(revision) == str(draft.get('revision')):
        mode = draft.get('mode', '')
    elif draft:
        draft = {}
    if step == 'complete':
        return redirect(request, '/?first_index=finished' if 'indexed' in choices else '/')
    if step == 'progress':
        return redirect(request, '/')
    can_edit = allowed(request.state.principal, step)
    context = {}
    if can_edit:
        try:
            context = _context(step, choices)
        except (ValueError, RuntimeError, OSError) as exc:
            error = error or str(exc)
    return templates.TemplateResponse(request=request, name='admin/first_index.html',
        context=dict(step=step, embedding_memory_warning=os.getenv("ROKORAG_EMBEDDING_MEMORY_WARNING"),
                     embedding_memory_guidance=os.getenv("ROKORAG_EMBEDDING_MEMORY_GUIDANCE"),
                     revision=revision, choices=choices, title=TITLES[step], can_edit=can_edit,
                     default_model=DEFAULT_MODEL, error=error, mode=mode, draft=draft, **context), headers={'Cache-Control': 'no-store'})


def _pipeline(step, choices, form, request, api, conn=None):
    """Stage answers and return the next step; only review activates and verifies the profile."""
    def change(name, action):
        """Record setup configuration changes under the current administrator's audit context."""
        return audit_call(request.state.audit_context, 'configuration.change', name, action)
    if step == 'embedding':
        route = form.get('route')
        if route not in ('local_fastembed', 'cloud_bifrost'):
            raise ValueError('Choose where embeddings should be created.')
        if choices.get('route') != route:
            choices.clear()
        choices['route'] = route
        return 'provider' if route == 'cloud_bifrost' else 'model'
    if step == 'provider':
        provider = ModelSourceStore().source(form.get('provider'))
        choices.update(provider=str(provider.id), provider_label=provider.local_name or provider.provider)
        return 'model'
    if step == 'download':
        service = FastEmbedModelService.from_environment()
        name = choices['model']
        if form.get('action') == 'download':
            change('download_embedding_model', lambda: service.start_download(name))
            return 'download'
        if form.get('action') == 'stop':
            change('stop_embedding_download', lambda: service.stop_download(name))
            return 'download'
        if form.get('action') == 'continue' and service.download_status(name)['state'] == 'complete':
            return 'docling'
        raise ValueError('Download the selected model before continuing.')
    if step == 'model':
        name = str(form.get('model') or '')
        if choices['route'] == 'local_fastembed':
            service = FastEmbedModelService.from_environment()
            model = service.get_model(name)
            choices.update(model=name, model_label=name, dimensions=model.dimensions)
            if model.downloaded:
                return 'docling'
            change('download_embedding_model', lambda: service.start_download(name))
            return 'download'
        else:
            model = next((m for m in _models(choices['provider']) if str(m.model_id) == name), None)
            if model is None:
                raise ValueError('Add and select an active embedding model for this provider.')
            dimensions = model.output_vector_size or int(form.get('dimensions') or 0)
            if dimensions <= 0:
                raise ValueError('Enter the embedding dimensions reported by the provider.')
            choices.update(model=name, model_label=model.model_name, dimensions=dimensions)
        return 'docling'
    if step == 'docling':
        options = api.docling_parsing_options()
        choices['audio'] = form.get('audio_enabled') == 'on' if options['audio_available'] else None
        choices['ocr'] = form.get('ocr') == 'on'
        choices['enrichments'] = ({key: form.get(key) == 'on' for key in ('code', 'formula')}
                                  if options['gpu_available'] else None)
        return 'review'
    profiles = EmbeddingProfileService.from_environment(audit_context=request.state.audit_context)
    if choices['route'] == 'local_fastembed':
        change('apply_embedding_config', lambda: profiles.set_local_selection(choices['model'], choices['dimensions']))
    else:
        model = next((m for m in _models(choices['provider']) if str(m.model_id) == choices['model']), None)
        if not model:
            raise ValueError('The selected embedding model is unavailable. Go back and choose another.')
        change('apply_embedding_config', lambda: profiles.set_cloud_selection(model, choices['dimensions']))
    options = api.docling_parsing_options()
    api.save_docling_parsing_options(choices['ocr'], choices['enrichments'], options['timeout_seconds'], choices.get('audio'))
    signature = pipeline_signature(conn)
    checked = api.verify_pipeline(UUID(form['attempt']) if form.get('attempt') else None)
    if signature != pipeline_signature(conn) or any(checked[key] != choices[key] for key in ('route', 'model', 'dimensions')):
        raise ValueError('The active embedding settings changed. Review the pipeline and test again.')
    choices['verified'] = signature
    return 'location'


def _storage(step, choices, form, api, audit=None):
    """Verify the chosen Native resources and reserve a stable UUID before publishing a full job."""
    if step == 'location':
        source_id = str(UUID(str(form.get('source') or choices.get('source'))))
        source = next((s for s in api.storage_sources() if s.source_id == source_id and s.is_native), None)
        if source and not source.can_browse:
            audit_call(audit, 'storage.settings', 'activate_storage_source',
                       lambda: api.storage_action(source_id, 'activate', source.revision))
            source = next((s for s in api.storage_sources() if s.source_id == source_id and s.is_native), None)
        if not source or not source.can_browse:
            raise ValueError(getattr(source, 'health_message', '') or 'Native cannot browse this location. Check its path and file access permissions.')
        result = api.storage_action(source_id, 'probe', source.revision)
        if result.get('probe_succeeded') is not True:
            raise ValueError(result.get('probe_message') or 'Native could not verify this location.')
        choices.update(source=source_id, source_label=source.display_name)
        return 'folder'
    if step == 'folder':
        folder = WatchedFolderService.from_environment().get_folder(UUID(str(form.get('folder') or choices.get('folder'))))
        if folder.source_id != choices['source'] or not folder.is_active:
            raise ValueError('Choose an enabled watched folder in the verified location.')
        identity = api.inspect_mount(folder.source_id, folder.folder_path)
        if (identity.device_id, identity.directory_id) != (folder.filesystem_device_id, folder.filesystem_directory_id):
            raise ValueError('Folder identity changed. Verify the watched folder again.')
        choices.update(folder=str(folder.folder_id), folder_label=folder.folder_path)
        return 'schedule'
    if step == 'schedule':
        scheduled = form.get('action') != 'skip'
        if scheduled and not api.sync_schedule(choices['folder']):
            raise ValueError('Save the sync schedule or choose Skip for now.')
        choices.update(scheduled=scheduled, job=str(uuid4()))
        return 'index'
    if step == 'index':
        if form.get('action') == 'skip':
            return 'complete'
        api.start_first_index(choices['folder'], choices['job'])
        return 'progress'
    # Old browser tabs can submit the former retry action after an upgrade.
    # Job controls now live in Indexing; preserve the original reservation.
    return 'progress'


def _save_storage(step, choices, form, api, audit):
    """Save the new Native resource or select an existing ID for a separate, retryable verification."""
    if step == 'location':
        if form.get('source'):
            source = next((s for s in api.storage_sources() if s.is_native and s.source_id == form['source']), None)
            if not source:
                raise ValueError('Choose an available Native location.')
        else:
            capabilities = api.storage_capabilities()
            if not capabilities.get('native') or not capabilities.get('connected'):
                raise ValueError('Connect the Native Agent before adding a location.')
            values = StorageSourceInput(display_name=str(form.get('display_name') or '').strip(),
                                        source_type=str(form.get('source_type') or ''),
                                        source_location=str(form.get('source_location') or '').strip(), auth_mode='service_context')
            source = audit_call(audit, 'storage.settings', 'create_storage_source', lambda: api.create_storage_source(values))
        if choices.get('source') != source.source_id:
            choices.pop('folder', None)
            choices.pop('folder_label', None)
        choices.update(source=source.source_id, source_label=source.display_name)
    else:
        service = WatchedFolderService.from_environment()
        if form.get('folder'):
            folder = service.get_folder(UUID(form['folder']))
            if folder.source_id != choices['source'] or not folder.is_active:
                raise ValueError('Choose an enabled watched folder in this location.')
        else:
            if not form.get('folder_path'):
                raise ValueError('Choose the location root or a folder beneath it.')
            values = WatchedFolderInput(source_id=choices['source'], folder_path=form['folder_path'],
                                        include_patterns=str(form.get('include_patterns') or ''),
                                        exclude_patterns=str(form.get('exclude_patterns') or ''))
            folder = audit_call(audit, 'storage.settings', 'create_watched_folder', lambda: service.create_folder(values))
        choices.update(folder=str(folder.folder_id), folder_label=folder.folder_path)
    choices['pending_verification'] = step


def submit(request, form):
    """Serialize one answer, check the step's role, and redirect stale or duplicate submissions."""
    api = IndexingService.from_environment()
    revision = int(form['revision'])
    if read_state()[1] != revision:
        raise StaleStep('Setup has advanced. Review the current step.')
    verify_created = False
    with edit_state(revision) as (conn, step, choices):
        if step in ('progress', 'complete'):
            return step
        if not allowed(request.state.principal, step):
            raise HTTPException(403, 'This setup step requires another administrator role.')
        if form.get('action') == 'back':
            if step == 'download' and FastEmbedModelService.from_environment().download_status(
                    choices['model'])['state'] not in ('failed', 'stopped', 'complete'):
                raise ValueError('Stop the download before returning to model selection.')
            previous = {'provider': 'embedding', 'model': 'provider' if choices['route'] == 'cloud_bifrost' else 'embedding',
                        'download': 'model', 'docling': 'model', 'review': 'docling', 'location': 'review', 'folder': 'location', 'schedule': 'folder',
                        'index': 'schedule'}
            if step not in previous:
                raise ValueError('This step cannot be reopened.')
            target = previous[step]
        elif step in PIPELINE:
            target = _pipeline(step, choices, form, request, api, conn)
        elif step in ('location', 'folder') and form.get('action') != 'verify_saved':
            _save_storage(step, choices, form, api, request.state.audit_context)
            # Commit the resource ID before any activation, probe or subsequent
            # identity check. A failed verification resumes with this same ID.
            target = step
            verify_created = True
        else:
            target = _storage(step, choices, {} if step in ('location', 'folder') else form, api, request.state.audit_context)
            if choices.get('pending_verification') == step:
                choices.pop('pending_verification')
        advance(conn, target, choices)
    if verify_created:
        with edit_state(revision + 1) as (conn, step, choices):
            target = _storage(step, choices, {}, api, request.state.audit_context)
            choices.pop('pending_verification', None)
            advance(conn, target, choices)
    return target


@router.post(URL, response_class=HTMLResponse)
async def answer(request: Request):
    """Process a CSRF-protected answer off the event loop; keep the step available after failure."""
    form = await request.form()
    try:
        target = await asyncio.to_thread(submit, request, form)
    except StaleStep:
        return redirect(request, URL)
    except (ValueError, RuntimeError, KeyError, OSError) as exc:
        return await asyncio.to_thread(_render, request, str(exc), '', form)
    except psycopg.Error:
        return await asyncio.to_thread(page, request, 'Setup progress could not be saved. Refresh and retry.')
    return redirect(request, '/' if target in ('complete', 'progress') else URL)
