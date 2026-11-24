# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""RokoRAG policy boundary. Bifrost is private to this process's container."""
import asyncio
import hashlib
import json
import os
import secrets
from pathlib import Path
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from shared.model_sources import ModelSourceStore, ModelSourceError
from shared.provider_credentials import ProviderCredentialClient, ProviderCredentialError
from shared.run_credentials import RunCredentialCache
from shared.model_providers import PROVIDERS, CUSTOM_BASES, bedrock_region, validate_bedrock_model

FORBIDDEN = {'api_key', 'api_base', 'api_version', 'base_url', 'api_base_url',
             'custom_llm_provider', 'model_info', 'bifrost_params', 'litellm_params', 'client',
             'extra_headers', 'headers', 'organization', 'bifrost_credential_name', 'litellm_credential_name',
             'fallbacks', 'provider', 'extra_fields', 'extra_params'}


def redact(value, key):
    """Redact decoded JSON strings too, including escaped provider error text."""
    if isinstance(value, str):
        return value.replace(key, '[redacted]') if key else value
    if isinstance(value, list):
        return [redact(item, key) for item in value]
    if isinstance(value, dict):
        return {redact(k, key): redact(v, key) for k, v in value.items()}
    return value


def provider_config(source):
    definition = PROVIDERS.get(source.provider)
    if definition is None or definition.unavailable:
        raise HTTPException(400, definition.unavailable if definition else 'Unknown model provider.')
    base = 'openai' if source.provider == 'local' else source.provider
    endpoint = source.endpoint.rstrip('/')
    if base == 'bedrock':
        try:
            bedrock_region(endpoint)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
    # Our saved source endpoint is an API root (usually ending in /v1).
    # Explicit paths also preserve custom prefixes without appending /v1 twice.
    suffix = '/messages' if base == 'anthropic' else '/chat/completions'
    if base == 'anthropic' and not endpoint.endswith('/v1'):
        endpoint += '/v1'
    paths = {'chat_completion': suffix, 'chat_completion_stream': suffix,
             'embedding': '/embeddings', 'text_completion': '/completions',
             'text_completion_stream': '/completions'}
    # Do not set is_key_less: Bifrost would omit the supplied auth header.
    config = {'network_config': {'base_url': endpoint, 'allow_private_network': True,
                                 'max_retries': 0, 'default_request_timeout_in_seconds': 300},
              'send_back_raw_request': False, 'send_back_raw_response': False,
              'store_raw_request_response': False}
    if base in CUSTOM_BASES:
        config['custom_provider_config'] = {'base_provider_type': base}
        if base in {'openai', 'anthropic'}:
            config['custom_provider_config']['request_path_overrides'] = paths
    if source.api_version:
        if base != 'anthropic':
            raise HTTPException(400, 'API version is supported only for Anthropic connections. Clear it for this provider.')
        config['network_config']['extra_headers'] = {'anthropic-version': source.api_version}
    # Immutable routing identity prevents concurrent requests from changing each
    # other's destination. No provider credential is included in this configuration.
    digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:24]
    return ('rokorag-' + digest if base in CUSTOM_BASES else base), config


class Gateway:
    def __init__(self, store=None, credentials=None, client=None, setup_token=None, catalog=None):
        self.store = store or ModelSourceStore()
        self.credentials = credentials or ProviderCredentialClient()
        self.cache = RunCredentialCache(self.store, self.credentials)
        self.client = client or httpx.AsyncClient(base_url='http://127.0.0.1:8080',
            timeout=httpx.Timeout(310, connect=5), follow_redirects=False, trust_env=False)
        self.setup_token = setup_token or secrets.token_urlsafe(32)
        self.providers = set()
        self.provider_configs = {}
        self.lock = asyncio.Lock()
        self.catalog = catalog if catalog is not None else json.loads(
            Path(os.environ.get('BIFROST_CATALOG', '/app/deployment/bifrost/catalog.json')).read_text())

    def prepare(self, data):
        if FORBIDDEN.intersection(data):
            raise HTTPException(400, 'Provider connection overrides are not allowed; select a configured model.')
        try:
            row = self.store.deployment(str(UUID(str(data.get('model', '')))))
            if not row['is_active']:
                raise HTTPException(409, 'The selected model is disabled. Enable it in Pipeline Config.')
            if row['sync_state'] != 'applied':
                raise HTTPException(409, 'The selected model has unapplied changes. Retry application in Pipeline Config.')
            source = self.store.source(row['source_id'])
            if source.provider == 'bedrock':
                try:
                    bedrock_region(source.endpoint)
                    validate_bedrock_model(row['provider_model_name'])
                except ValueError as error:
                    raise ModelSourceError(str(error)) from None
        except (ValueError, ModelSourceError) as error:
            raise HTTPException(400, str(error) if isinstance(error, ModelSourceError) else 'Select a registered model ID.') from None
        try:
            metadata = data.get('metadata') or {}
            run = metadata.get('rokorag_sync_run')
            if source.credential_id and run:
                job = str(UUID(str(run['job_id'])))
                number = run['run_number']
                if type(number) is not int or number < 1:
                    raise ValueError('Invalid run')
                key = self.cache.get((job, number, str(source.credential_id), source.endpoint))
            else:
                key = self.credentials.resolve(source.credential_id, source.endpoint) if source.credential_id else 'rokorag-local-no-auth'
        except Exception as error:
            detail = str(error) if isinstance(error, ProviderCredentialError) else 'Provider credential lookup failed.'
            raise HTTPException(503, 'ROKORAG_CREDENTIAL_UNAVAILABLE: ' + detail,
                                headers={'X-ROKORAG-Failure': 'credential_unavailable'}) from None
        return row, source, key

    async def ensure_provider(self, source):
        name, config = provider_config(source)
        async with self.lock:
            if name in self.provider_configs and self.provider_configs[name] != config:
                raise HTTPException(409, 'This Bifrost provider supports one endpoint configuration per gateway. '
                                    'Use the same endpoint for its connections, or restart the gateway after changing it.')
            if name not in self.providers:
                response = await self.client.post('/api/providers', json={'provider': name, **config},
                    headers={'X-Bifrost-Setup-Token': self.setup_token})
                if response.status_code not in (200, 201, 409):
                    raise HTTPException(502, f'Bifrost provider configuration failed (HTTP {response.status_code}).')
                # Dynamic providers need a key record to initialize their runtime.
                # This is deliberately NOT a usable credential. Every inference
                # supplies its Native-resolved key via the direct-key mechanism.
                placeholder = {'name': name, 'value': 'rokorag-runtime-required', 'weight': 1, 'models': ['*']}
                if source.provider == 'bedrock':
                    placeholder['bedrock_key_config'] = {'region': bedrock_region(source.endpoint)}
                response = await self.client.post(f'/api/providers/{name}/keys',
                    json=placeholder, headers={'X-Bifrost-Setup-Token': self.setup_token})
                if response.status_code not in (200, 201, 409):
                    raise HTTPException(502, f'Bifrost runtime initialization failed (HTTP {response.status_code}).')
                self.providers.add(name)
                self.provider_configs[name] = config
        return name

    def model_view(self, row):
        """Render one stored deployment with canonical and legacy metadata keys."""
        source = self.store.source(row['source_id'])
        model = row['provider_model_name']
        info = dict(self.catalog.get(model) or self.catalog.get(f'{source.bifrost_provider}/{model}') or {})
        info.update(id=str(row['id']), blocked=not row['is_active'])
        params = {'model': f'{source.bifrost_provider}/{model}', 'api_base': source.endpoint}
        return {'model_name': row['model_name'], 'model_info': info,
                'bifrost_params': params, 'litellm_params': params}


def create_app(gateway, master_key):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware('http')
    async def authenticate(request, call_next):
        if request.url.path != '/health/liveliness':
            supplied = request.headers.get('authorization', '')
            if not master_key or not secrets.compare_digest(supplied, 'Bearer ' + master_key):
                return JSONResponse({'detail': 'Model gateway authentication required.'}, status_code=401)
        try:
            return await call_next(request)
        except httpx.HTTPError:
            return JSONResponse({'detail': 'Bifrost is unavailable. Check the model gateway service.'}, status_code=502)
        except ModelSourceError as error:
            return JSONResponse({'detail': str(error)}, status_code=503)

    @app.get('/health/liveliness')
    async def health():
        response = await gateway.client.get('/health')
        if response.status_code != 200:
            raise HTTPException(503, 'Bifrost is not ready.')
        return {'status': 'ok', 'gateway': 'bifrost'}

    @app.get('/v2/model/info')
    async def models(bifrost_model_id: str | None = None, litellm_model_id: str | None = None):
        """List deployments or filter by ID, preferring the canonical query key."""
        model_id = bifrost_model_id if bifrost_model_id is not None else litellm_model_id
        def read():
            rows = [gateway.store.deployment(model_id)] if model_id else gateway.store.deployments()
            return {'data': [gateway.model_view(row) for row in rows]}
        return await run_in_threadpool(read)

    @app.post('/models/{model_id}/sync')
    async def sync(model_id: str):
        row = await run_in_threadpool(gateway.store.deployment, model_id)
        source = await run_in_threadpool(gateway.store.source, row['source_id'])
        await gateway.ensure_provider(source)
        return {'status': 'ready'}

    @app.post('/embeddings')
    @app.post('/chat/completions')
    @app.post('/v1/embeddings')
    @app.post('/v1/chat/completions')
    async def inference(request: Request):
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(400, 'Expected a JSON request.') from None
        if not isinstance(data, dict):
            raise HTTPException(400, 'Expected a JSON object.')
        row, source, key = await run_in_threadpool(gateway.prepare, data)
        name = await gateway.ensure_provider(source)
        payload = {k: v for k, v in data.items() if k != 'metadata'}
        cohere_embedding = request.url.path.endswith('/embeddings') and (source.provider == 'cohere'
            or (source.provider == 'bedrock' and 'cohere.embed' in row['provider_model_name']))
        if cohere_embedding:
            purpose = (data.get('metadata') or {}).get('rokorag_embedding_input_type', 'document')
            if purpose not in {'query', 'document'}:
                raise HTTPException(400, 'Unknown embedding input type.')
            payload['extra_params'] = {'input_type': payload.pop('input_type',
                'search_query' if purpose == 'query' else 'search_document'), 'truncate': 'NONE'}
        payload['model'] = name + '/' + row['provider_model_name']
        if source.provider == 'bedrock':
            # A direct key has no BedrockKeyConfig. Bifrost accepts the region
            # in its model identifier, so it reaches the Native-authorized host.
            model = row['provider_model_name']
            payload['model'] = name + '/' + bedrock_region(source.endpoint) + '/' + model
        path = '/openai/v1/' + ('embeddings' if request.url.path.endswith('/embeddings') else 'chat/completions')
        headers = {'Authorization': 'Bearer ' + key, 'x-bf-direct-key': 'true', 'x-model-provider': name}
        if cohere_embedding:
            # The private Bifrost parameter catalog is empty. Preserve Cohere's
            # explicit input_type instead of filtering it back to its default.
            headers['x-bf-passthrough-extra-params'] = 'true'
        outgoing = gateway.client.build_request('POST', path, json=payload,
            headers=headers)
        response = await gateway.client.send(outgoing, stream=True)
        if response.status_code >= 300 or not payload.get('stream'):
            try:
                body = await response.aread()
                try:
                    result = redact(json.loads(body), key)
                except ValueError:
                    result = {'error': {'message': 'Bifrost returned an invalid response.'}}
                headers = {}
                retry = response.headers.get('retry-after', '')
                if response.status_code == 429 and retry.isdecimal():
                    headers['Retry-After'] = retry
                return JSONResponse(result, status_code=response.status_code, headers=headers)
            finally:
                await response.aclose()
        async def events():
            try:
                # Parse SSE data before redacting: providers may JSON-escape keys.
                # One event is buffered, never the whole response.
                async for line in response.aiter_lines():
                    if len(line) > 4 * 1024 * 1024:
                        yield 'data: {"error":{"message":"Model stream event exceeded the limit."}}\n\n'
                        return
                    if line.startswith('data:') and line[5:].strip() != '[DONE]':
                        try:
                            line = 'data: ' + json.dumps(redact(json.loads(line[5:]), key))
                        except ValueError:
                            line = 'data: {"error":{"message":"Invalid model stream event."}}'
                    else:
                        line = redact(line, key)
                    yield line + '\n'
            except httpx.HTTPError:
                yield 'data: {"error":{"message":"Model stream interrupted. Retry the request."}}\n\n'
            finally:
                await response.aclose()
        return StreamingResponse(events(), media_type='text/event-stream', headers={'Cache-Control': 'no-store'})

    return app
