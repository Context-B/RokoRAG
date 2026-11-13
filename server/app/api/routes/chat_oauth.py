# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Narrow OAuth forwarding over the existing certificate-paired Native channel."""
import os
import logging
from uuid import UUID
from shared.oauth_diagnostics import request_id, error_code, error_details, grant_type, sanitize

from fastapi import APIRouter, Request, Depends
from pydantic import BaseModel, Field
from app.services.console_storage_authorization import require_chat_administrator
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from app.services.native_storage_service import NativeStorageService, NativeStorageError
from shared.chat_providers import provider_path
from typing import Literal

from app.api.audited_admin_route import AuditedIdentityRoute

router = APIRouter(route_class=AuditedIdentityRoute, )


class SetupActivityRequest(BaseModel):
    operation: Literal['tools/list', 'tools/call']
    attempt: UUID | None = None


@router.post('/api/v1/chat/direct/setup-activity')
def local_setup_activity(activity: SetupActivityRequest, request: Request):
    from app.api.routes.search import native_identity
    from shared.local_claude import LocalClaudeStore, LocalChatgptStore
    from shared.model_sources import ModelSourceError
    _, token = native_identity(request.headers.get('authorization', ''), 'direct')
    try:
        store = LocalChatgptStore() if request.headers.get('x-rokorag-local-client') == 'chatgpt' else LocalClaudeStore()
        if activity.attempt is None:
            return {'attempts': [str(r['attempt']) for r in store.active()]}
        store.record(str(activity.attempt), 'activity', token=token)
        return {'recorded': True}
    except (ModelSourceError, NativeStorageError):
        return JSONResponse({'error': 'verification_unavailable'}, status_code=503)


@router.post('/api/v1/chat/claude/setup-activity')
@router.post('/api/v1/chat/openai/setup-activity')
def setup_activity(activity: SetupActivityRequest, request: Request):
    # Internal backend endpoint, never published through the MCP routes. Validate
    # the bearer even though the MCP middleware has already authenticated it.
    from app.api.routes.search import native_identity
    from shared.chat_setup import SetupStore
    from shared.model_sources import ModelSourceError
    provider = 'openai' if '/openai/' in request.url.path else 'claude'
    _, token = native_identity(request.headers.get('authorization', ''), provider)
    try:
        store = SetupStore()
        if activity.attempt is None:
            return JSONResponse({'attempts': [str(row['attempt']) for row in store.activity_attempts(provider)]},
                                headers={'Cache-Control': 'no-store'})
        store.record_activity(str(activity.attempt), token, activity.operation, provider)
        return JSONResponse({'recorded': True}, headers={'Cache-Control': 'no-store'})
    except ModelSourceError:
        logging.getLogger(__name__).exception('Claude setup activity verification unavailable')
        return JSONResponse({'error': 'verification_unavailable'}, status_code=503,
                            headers={'Cache-Control': 'no-store'})


@router.get('/api/v1/chat/claude/setup/{attempt}')
@router.get('/api/v1/chat/openai/setup/{attempt}')
def setup_challenge(attempt: str, request: Request):
    from uuid import UUID
    from shared.chat_setup import SetupStore
    from shared.model_sources import ModelSourceError
    exchange = request_id(request.headers.get('x-request-id'))
    headers = {'Cache-Control': 'no-store', 'X-Request-ID': exchange}
    try:
        attempt = str(UUID(attempt))
    except ValueError:
        return JSONResponse({'error': 'not_found'}, status_code=404, headers=headers)
    try:
        provider = 'openai' if '/openai/' in request.url.path else 'claude'
        rows = SetupStore().query('''SELECT s.challenge FROM ai.chat_setup s
            JOIN ai.chat_clients c ON c.id=s.client_id WHERE c.provider=%s AND c.enabled
            AND s.revision=c.revision AND s.attempt=%s AND s.phase='address'
            AND s.updated_at > now()-interval '10 minutes' ''', (provider, attempt))
        if rows:
            return JSONResponse({'challenge': str(rows[0]['challenge'])}, headers=headers)
    except (ModelSourceError, KeyError):
        logging.getLogger(__name__).exception('Setup challenge unavailable request_id=%s', exchange)
        return JSONResponse({'error': 'setup_backend_unavailable', 'request_id': exchange}, status_code=503, headers=headers)
    return JSONResponse({'error': 'not_found'}, status_code=404, headers=headers)


@router.get('/api/v1/chat/direct/status')
async def direct_status():
    from shared.direct_mcp import active_configuration, origin, DirectMcpStore
    try:
        if not await run_in_threadpool(lambda: DirectMcpStore().get()['enabled']):
            return JSONResponse({'ready': False}, status_code=404)
        await run_in_threadpool(active_configuration)
        return JSONResponse({'ready': True, 'origin': origin()}, headers={'Cache-Control': 'no-store'})
    except (ValueError, RuntimeError, OSError):
        return JSONResponse({'ready': False}, status_code=503, headers={'Cache-Control': 'no-store'})


class ChatApproval(BaseModel):
    code: str = Field(pattern=r'^[0-9A-F]{32}$', max_length=32)
    provider: Literal['openai', 'claude', 'direct'] = 'openai'


class DirectConnectionRequest(BaseModel):
    operation: Literal['list', 'rename', 'revoke']
    id: str | None = Field(default=None, pattern=r'^[0-9a-f]{32}$')
    name: str | None = Field(default=None, min_length=1, max_length=100)


class DirectConnection(BaseModel):
    id: str = Field(pattern=r'^[0-9a-f]{32}$')
    name: str = Field(min_length=1, max_length=100)
    authorizedAt: str


@router.post('/api/v1/chat/direct/connections', dependencies=[Depends(require_chat_administrator)])
async def direct_connections(request: DirectConnectionRequest):
    headers = {'Cache-Control': 'no-store'}
    try:
        result = await run_in_threadpool(NativeStorageService()._exchange, 'POST', '/chat/direct/connections',
                                        request.model_dump(), limit=32768)
        if request.operation == 'list':
            public = [DirectConnection.model_validate(item).model_dump() for item in result['connections']]
            return JSONResponse({'connections': public, 'legacyApproval': result.get('legacyApproval') is True}, headers=headers)
        if result != {'changed': True}:
            raise ValueError()
        return JSONResponse(result, headers=headers)
    except NativeStorageError as error:
        return JSONResponse({'error': 'Connection management unavailable. Check Native connectivity and update both apps if needed.'},
                            status_code=404 if error.status == 404 else 503, headers=headers)
    except (ValueError, KeyError, TypeError):
        return JSONResponse({'error': 'Connection management unavailable.'}, status_code=503, headers=headers)


@router.post('/api/v1/chat/approve', dependencies=[Depends(require_chat_administrator)])
async def approve_chat(approval: ChatApproval):
    return JSONResponse({'error': 'approval_codes_retired',
        'error_description': 'Reconnect the chat client and sign in to RokoRAG. Approval codes are no longer used.'},
        status_code=410, headers={'Cache-Control': 'no-store'})

@router.post('/api/v1/chat/oauth/{operation}')
@router.post('/api/v1/chat/{provider}/oauth/{operation}')
async def chat_oauth(operation: str, request: Request, provider: str = 'openai'):
    exchange = request_id(request.headers.get('x-request-id'))
    headers = {'Cache-Control': 'no-store', 'Pragma': 'no-cache', 'X-Request-ID': exchange}
    if (provider not in {'openai', 'claude', 'direct'} or
            os.environ.get('MCP_AUTH_MODE', 'native_single_user') != 'native_single_user' or
            operation not in {'resource', 'metadata', 'register', 'token', 'authorize', 'windows'}):
        return JSONResponse({'error': 'invalid_request'}, status_code=404, headers=headers)
    if provider == 'openai' and operation in {'authorize', 'windows'}:
        from shared.openai_runtime import read
        if operation == 'windows' or read()['mode'] != 'cloudflare':
            return JSONResponse({'error': 'invalid_request'}, status_code=404, headers=headers)
    body = bytearray()
    async for part in request.stream():
        body.extend(part)
        if len(body) > 32768:
            return JSONResponse({'error': 'invalid_request'}, status_code=413, headers=headers)
    try:
        origin = os.environ.get('ROKORAG_CLAUDE_ORIGIN', '')
        callbacks = None
        if provider == 'direct':
            from shared.direct_mcp import active_configuration, origin as direct_origin, approved_callbacks
            config = active_configuration()
            origin = direct_origin()
            callbacks = approved_callbacks(config['clients'])
        if provider == 'claude' and os.environ.get('ROKORAG_CLAUDE_RUNTIME_FILE'):
            from shared.claude_runtime import read_origin
            origin = read_origin()
            if not origin:
                raise ValueError()
        if provider == 'openai' and operation == 'authorize':
            from shared.openai_runtime import read
            runtime = read()
            if runtime['mode'] != 'cloudflare':
                raise ValueError()
            origin = runtime['origin']
        result = await run_in_threadpool(NativeStorageService()._exchange, 'POST', '/chat' + provider_path(provider) + '/oauth',
                                        {'operation': operation, 'body': body.decode('utf-8')}, limit=65536)
        if operation == 'authorize':
            from shared.chat_providers import authorization_response, public_origin
            authorization_response(result, origin if provider == 'direct' else public_origin(origin), callbacks, provider)
            from shared.chat_setup import observe_oauth
            await run_in_threadpool(observe_oauth, provider, operation, bytes(body), result['status'], result)
            return JSONResponse(result, headers=headers)
        if (not isinstance(result, dict) or type(result.get('status')) is not int
                or (result['status'] not in (200, 201) and not 400 <= result['status'] <= 599)
                or not isinstance(result.get('body'), dict)):
            raise ValueError()
        from shared.http_errors import retry_after
        retry = retry_after(result.get('retryAfter'))
        if retry:
            headers['Retry-After'] = retry
        if result['status'] >= 400:
            logging.getLogger(__name__).warning(
                'OAuth Native response request_id=%s provider=%s operation=%s grant_type=%s status=%s error=%s details=%s',
                exchange, provider, operation,
                grant_type(body.decode('utf-8')) if operation == 'token' else 'none',
                result['status'], sanitize(error_code(result['body']), body.decode('utf-8')),
                error_details(result['body'], body.decode('utf-8')))
        from shared.chat_setup import observe_oauth
        await run_in_threadpool(observe_oauth, provider, operation, bytes(body), result['status'], result['body'])
        return JSONResponse(result['body'], status_code=result['status'], headers=headers)
    except UnicodeError:
        return JSONResponse({'error': 'invalid_request'}, status_code=400, headers=headers)
    except NativeStorageError as error:
        status = error.status if 400 <= error.status <= 599 else 502
        logging.getLogger(__name__).warning('OAuth Native transport failure request_id=%s provider=%s operation=%s status=%s',
                                           exchange, provider, operation, status)
        return JSONResponse({'error': 'temporarily_unavailable'}, status_code=status, headers=headers)
    except ValueError:
        return JSONResponse({'error': 'temporarily_unavailable'}, status_code=503, headers=headers)


class ChatRevocation(BaseModel):
    provider: Literal['openai', 'claude', 'direct', 'all']


class EnterpriseSettings(BaseModel):
    mode: Literal['native_single_user', 'entra', 'okta'] = 'native_single_user'
    tenantId: str = Field(default='', max_length=36)
    clientId: str = Field(default='', max_length=128)
    oktaOrigin: str = Field(default='', max_length=256)
    oktaClientId: str = Field(default='', max_length=128)
    sidAttribute: str = Field(default='adSid', pattern=r'^[a-zA-Z][a-zA-Z0-9_]{0,63}$')
    managedClientId: str = Field(default='', max_length=256)
    oktaKeyId: str = Field(default='', max_length=128)
    sidCacheMinutes: int = Field(default=30, ge=1, le=1440)


class EnterpriseConfiguration(BaseModel):
    settings: EnterpriseSettings
    secret: str = Field(default='', max_length=2560)
    managedSecret: str = Field(default='', max_length=512)


async def _enterprise_identity(operation: str, configuration: EnterpriseConfiguration | None, provider: str):
    if operation not in {'status', 'configure'} or (operation == 'configure' and configuration is None):
        return JSONResponse({'error': 'invalid_request'}, status_code=400)
    if configuration and configuration.settings.mode == 'native_single_user':
        return JSONResponse({'error': 'identity_mode_is_deployment_owned'}, status_code=400)
    if configuration and configuration.settings.mode != 'native_single_user' and os.environ.get('MCP_DOCUMENT_AUTHZ_STUB') == 'true':
        return JSONResponse({'error': 'Disable the document authorization stub before enabling enterprise identity.'}, status_code=400)
    try:
        path = '/chat' + provider_path(provider) + '/identity/'
        result = await run_in_threadpool(NativeStorageService()._exchange, 'POST', path + operation,
                                        configuration.model_dump() if operation == 'configure' else {}, limit=4096)
        # Explicit allowlist prevents secret reflection by an unexpected response.
        public = EnterpriseSettings.model_validate(result).model_dump()
        return JSONResponse(public, headers={'Cache-Control': 'no-store'})
    except (NativeStorageError, ValueError):
        return JSONResponse({'error': 'Identity configuration unavailable. Check Native and the supplied settings.'}, status_code=503)


@router.post('/api/v1/chat/identity/{operation}', dependencies=[Depends(require_chat_administrator)])
async def enterprise_identity(operation: str, configuration: EnterpriseConfiguration | None = None):
    return await _enterprise_identity(operation, configuration, provider='openai')


@router.post('/api/v1/chat/claude/identity/{operation}', dependencies=[Depends(require_chat_administrator)])
async def claude_enterprise_identity(operation: str, configuration: EnterpriseConfiguration | None = None):
    return await _enterprise_identity(operation, configuration, provider='claude')


@router.post('/api/v1/chat/revoke', dependencies=[Depends(require_chat_administrator)])
async def revoke_chat(request: ChatRevocation):
    providers = ('openai', 'claude', 'direct') if request.provider == 'all' else (request.provider,)
    try:
        for provider in providers:
            result = await run_in_threadpool(NativeStorageService()._exchange, 'POST',
                '/chat' + provider_path(provider) + '/revoke', {}, limit=4096)
            if result != {'revoked': True}:
                raise ValueError()
        return JSONResponse({'revoked': True}, headers={'Cache-Control': 'no-store'})
    except (NativeStorageError, ValueError):
        return JSONResponse({'error': 'revocation_incomplete'}, status_code=503,
                            headers={'Cache-Control': 'no-store'})


@router.post('/api/v1/chat/direct/identity/{operation}', dependencies=[Depends(require_chat_administrator)])
async def direct_enterprise_identity(operation: str, configuration: EnterpriseConfiguration | None = None):
    return await _enterprise_identity(operation, configuration, provider='direct')
