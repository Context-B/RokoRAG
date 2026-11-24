from shared.audit_operations import call as audit_call
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Console key entry with transient forwarding to Native credential storage."""
import asyncio
from uuid import uuid4, UUID
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from shared.model_sources import ModelSource, ModelSourceStore, ModelSourceError
from shared.provider_credentials import ProviderCredentialClient, ProviderCredentialError
from shared.model_providers import PROVIDERS, provider_label
from shared.audit_operations import operation
from console.services.bifrost_model_service import BifrostModelService, BifrostModelError

router = APIRouter()
templates = Jinja2Templates(directory='console/templates')
templates.env.globals.update(model_providers=PROVIDERS, provider_label=provider_label)


def page(request, *, message='', error='', editing=None):
    try:
        store = ModelSourceStore()
        sources = store.list_sources()
        usage_counts = store.usage_counts()
    except ModelSourceError as exc:
        sources, usage_counts, error = [], {}, str(exc)
    credential_available = None
    if editing and editing.credential_id and editing.credential_id != 'new':
        try:
            credential_available = ProviderCredentialClient(audit_context=request.state.audit_context).call(
                'Status', str(editing.credential_id), editing.endpoint).available is True
        except ProviderCredentialError:
            pass  # Unknown is distinct from a confirmed missing credential.
    response = templates.TemplateResponse(request=request, name='admin/partials/model_sources.html',
        context={'sources': sources, 'message': message, 'error': error,
                 'editing': editing, 'usage_counts': usage_counts,
                 'credential_available': credential_available})
    response.headers['HX-Trigger'] = 'modelsChanged'
    response.headers['Cache-Control'] = 'no-store'
    return response


@router.get('/admin/ai/sources', response_class=HTMLResponse)
def sources(request: Request):
    return page(request)


@router.get('/admin/ai/sources/{source_id}/edit', response_class=HTMLResponse)
def edit(request: Request, source_id: str):
    try:
        return page(request, editing=ModelSourceStore().source(source_id))
    except (ModelSourceError, ValueError) as exc:
        return page(request, error=str(exc))


@router.get('/admin/ai/sources/new', response_class=HTMLResponse)
def new(request: Request):
    return page(request, editing=ModelSource('', 'openai', '', credential_id='new'))


@router.post('/admin/ai/sources', response_class=HTMLResponse)
async def save(request: Request):
    form = await request.form()
    key = str(form.get('api_key') or '').strip()
    key_stored = False
    draft = ModelSource(str(form.get('id') or ''), str(form.get('provider') or ''),
                        str(form.get('endpoint') or ''), str(form.get('api_version') or ''),
                        str(form.get('credential_id') or ''), str(form.get('local_name') or ''))
    try:
        store = ModelSourceStore()
        sources = await asyncio.to_thread(store.list_sources)
        source_id = str(UUID(str(form.get('id')))) if form.get('id') else str(uuid4())
        previous = next((s for s in sources if str(s.id) == source_id), None)
        if form.get('id') and previous is None:
            raise ModelSourceError('The source no longer exists. Reload the page.')
        credential_id = form.get('credential_id') or None
        if credential_id == 'new':
            if not key:
                raise ModelSourceError('Enter an API key for the new credential.')
            credential_id = str(uuid4())
        elif credential_id:
            if str(credential_id) not in {str(s.credential_id) for s in sources if s.credential_id}:
                raise ModelSourceError('Select an existing credential or create a new one.')
        elif key:
            raise ModelSourceError('Select a credential option to store the entered key.')
        if key and (len(key.encode('utf-8')) > 2560 or any(c.isspace() for c in key)):
            raise ModelSourceError('API keys must contain no whitespace and be at most 2560 bytes.')
        source = ModelSource(source_id, str(form.get('provider', '')),
            str(form.get('endpoint', '')), str(form.get('api_version', '')), credential_id,
            str(form.get('local_name') or ''))
        source.validate()
        if source.local_name and any(s.local_name and s.local_name.lower() == source.local_name.lower()
                                     and str(s.id) != source.id for s in sources):
            raise ModelSourceError('A local provider with this name already exists. Choose a unique name.')
        if previous and previous.provider != source.provider:
            raise ModelSourceError('Create a new source to change provider type.')
        if previous and previous.endpoint != source.endpoint and credential_id and not key:
            raise ModelSourceError('Enter the API key to authorize the changed endpoint.')
        if key:
            try:
                def store_key():
                    with store.credential_update(credential_id, source.endpoint):
                        ProviderCredentialClient(audit_context=request.state.audit_context).store(credential_id, source.endpoint, key)
                await asyncio.to_thread(store_key)
            except ProviderCredentialError:
                return page(request, editing=draft, error='Native storage did not confirm the key save. Source settings were not changed. Check connectivity and retry; the key may have been saved if the connection was interrupted.')
            key_stored = True
        elif credential_id:
            result = await asyncio.to_thread(ProviderCredentialClient(audit_context=request.state.audit_context).call, 'Status', credential_id, source.endpoint)
            if not result.available:
                raise ModelSourceError('No key is stored for this endpoint. Enter the key here before saving.')
        async with operation(request.state.audit_context, 'provider.save', source_id):
            await asyncio.to_thread(store.save, source)
        affected = sum(str(s.credential_id) == str(credential_id) and s.endpoint == source.endpoint
                       and str(s.id) != source.id for s in sources) if key_stored else 0
        message = 'Source saved.'
        if key_stored:
            message += ' API key stored securely. New requests use the saved key.'
            if affected:
                message += f' The replacement also applies to {affected} other source(s) sharing this credential and endpoint.'
        return page(request, message=message)
    except (ModelSourceError, ProviderCredentialError, ValueError) as exc:
        if key_stored:
            return page(request, editing=draft, error='The API key was stored, but source settings could not be saved. Existing sources sharing this credential and endpoint already use the saved key. Reload the page and retry the source change; enter the key again if creating a new credential.')
        return page(request, editing=draft, error=str(exc) if not isinstance(exc, ValueError) else 'Invalid source configuration.')
    finally:
        # Do not carry the submitted value into rendering, persistence, or errors.
        key = ''
        await form.close()


@router.post('/admin/ai/sources/{source_id}/{action}', response_class=HTMLResponse)
def action(request: Request, source_id: str, action: str):
    try:
        store = ModelSourceStore()
        source = store.source(source_id)
        if action == 'delete':
            audit_call(request.state.audit_context, 'configuration.change', 'action', lambda: store.delete(source_id))
            return page(request, message='Provider removed. Native credentials are retained for other authorized uses.')
        if action == 'status':
            if not source.credential_id:
                return page(request, message='This local source does not require a credential.')
            result = ProviderCredentialClient(audit_context=request.state.audit_context).call('Status',
                source.credential_id, source.endpoint)
            return page(request, message=('Credential available. New requests use the current key.' if result.available
                                          else 'No key is stored for this endpoint. Edit the source to enter a key.'))
        if action == 'test':
            models = [m for m in BifrostModelService.from_environment().list_models()
                      if m.source_id == source_id and m.is_active and m.sync_state == 'applied']
            if not models:
                raise ModelSourceError('Add and apply an active model for this source before testing.')
            model = models[0]
            service = BifrostModelService.from_environment()
            if model.mode == 'embedding':
                service._request('POST', '/embeddings', {'model': model.model_id, 'input': 'connection test'})
            else:
                service._request('POST', '/chat/completions', {'model': model.model_id,
                    'messages': [{'role': 'user', 'content': 'Reply OK.'}], 'max_tokens': 16})
            return page(request, message='Provider request succeeded.')
        raise ModelSourceError('Unknown source action.')
    except (ModelSourceError, ProviderCredentialError, BifrostModelError, ValueError) as exc:
        return page(request, error=str(exc))


@router.post('/admin/ai/models/{model_id}/retry', response_class=HTMLResponse)
def retry(request: Request, model_id: str):
    try:
        audit_call(request.state.audit_context, 'configuration.change', 'retry', lambda: BifrostModelService.from_environment().synchronize(model_id))
        return page(request, message='Model configuration applied.')
    except (ModelSourceError, BifrostModelError, ValueError) as exc:
        return page(request, error=str(exc))
