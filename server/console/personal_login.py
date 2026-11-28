"""Broker Personal login through the fixed MCP routes.

The personal_login endpoint handles authorizations and callbacks. The wizard
uses remote_login_status to check Keycloak discovery and the host's provisioning
record in PostgreSQL before offering sign-in.
"""
import os
import re
import json
from urllib.request import Request as UrlRequest, urlopen
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import psycopg

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from starlette.responses import HTMLResponse, RedirectResponse

from app.services.native_storage_service import NativeStorageService, NativeStorageError
from console.services.identity_bootstrap_service import IdentityBootstrapService, IdentityBootstrapError
from console.services.oidc_auth_service import OidcAuthService, OidcAuthError
from console.services.personal_authorization import PersonalAuthorization, PersonalGrant
from console.services.personal_login_repository import PersonalLoginRepository
from shared.chat_providers import provider_path
from shared.model_sources import ModelSourceError

router = APIRouter()
COOKIE = '__Host-rokorag_personal_login'
HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
           'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'", 'X-Content-Type-Options': 'nosniff'}


class PersonalRoutingError(OidcAuthError):
    pass


class PersonalProvisioningPending(PersonalRoutingError):
    """The deployment host has yet to record a Keycloak client for this origin."""


def verify_public_issuer(public):
    """Require Keycloak itself to advertise the configured public login address."""
    from shared.chat_providers import public_origin
    if not public.endswith('/identity'):
        raise PersonalRoutingError('The connection sign-in URL must use the /identity path.')
    try:
        public_origin(public[:-len('/identity')])
    except ValueError:
        raise PersonalRoutingError('The remote connection must have a public HTTPS hostname.') from None
    issuer = public + '/realms/rokorag'
    internal = os.environ.get('KEYCLOAK_URL', 'http://keycloak:8080').rstrip('/')
    try:
        from shared.identity_routing import proxy_headers
        request = UrlRequest(internal + '/realms/rokorag/.well-known/openid-configuration', headers=proxy_headers(public))
        with urlopen(request, timeout=5) as response:
            discovery = json.loads(response.read(65536))
    except (OSError, ValueError):
        raise PersonalRoutingError('Unable to verify the Keycloak sign-in address. Check identity service status and retry.') from None
    if (not isinstance(discovery, dict) or discovery.get('issuer') != issuer
            or discovery.get('authorization_endpoint') != issuer + '/protocol/openid-connect/auth'):
        raise PersonalRoutingError('Keycloak advertised a different sign-in address. Redeploy the current server release and check the identity proxy configuration.')


def provisioned_personal_client(provider, origin):
    """The deployment host owns these Keycloak clients; Console only matches them."""
    try:
        with psycopg.connect(os.environ['DATABASE_URL']) as connection:
            row = connection.execute('SELECT origin FROM admin.identity_personal_client WHERE provider=%s',
                                     (provider,)).fetchone()
    except psycopg.Error:
        raise PersonalRoutingError('Personal sign-in provisioning state is unavailable. Check the database.') from None
    if not row or row[0] != origin:
        raise PersonalProvisioningPending('Personal sign-in is not provisioned for this connection address. '
                                          'Rerun server setup on the deployment host.')
    return 'rokorag-personal-' + provider


def remote_login_status(provider):
    """Return wizard readiness and a safe message for the saved provider origin."""
    try:
        state = IdentityBootstrapService.from_environment().get_state()
        if state.setup_required:
            raise PersonalRoutingError('Complete identity setup before connecting the remote client.')
        if state.identity_mode != 'local' or os.environ.get('MCP_IDENTITY_MODE', 'native_single_user') != 'native_single_user':
            return {'ready': True, 'message': '', 'url': ''}
        origin = origin_for(provider)
        public = origin + '/identity'
        verify_public_issuer(public)
        try:
            provisioned_personal_client(provider, origin)
        except PersonalProvisioningPending:
            return {'ready': False, 'message': 'Waiting for the deployment host to provision Personal sign-in for this address.', 'url': ''}
        return {'ready': True, 'message': 'Personal sign-in is ready.', 'url': public}
    except (OidcAuthError, IdentityBootstrapError, KeyError, ValueError, ModelSourceError) as error:
        return {'ready': False, 'message': str(error) if isinstance(error, PersonalRoutingError) else 'Sign-in configuration is unavailable. Check identity setup and retry.', 'url': ''}


def ensure_public_identity(origin, provider='claude'):
    """Check this connection without changing any deployment-wide address."""
    if origin_for(provider) != origin:
        raise ValueError('Connection address changed. Reload setup and retry.')
    current = remote_login_status(provider)
    if not current['ready']:
        raise ValueError(current['message'])


@router.get('/personal/mode')
def personal_mode():
    from starlette.responses import JSONResponse
    try:
        state = IdentityBootstrapService.from_environment().get_state()
        if state.setup_required:
            return JSONResponse({'error': 'identity_setup_required'}, status_code=503, headers=HEADERS)
        return JSONResponse({'personal': state.identity_mode == 'local' and os.environ.get('MCP_IDENTITY_MODE', 'native_single_user') == 'native_single_user'}, headers=HEADERS)
    except IdentityBootstrapError:
        return JSONResponse({'error': 'identity_unavailable'}, status_code=503, headers=HEADERS)


class LoginRequest(BaseModel):
    origin: str = Field(default='', max_length=2048)
    query: str = Field(default='', max_length=16384)
    cookie: str = Field(default='', max_length=128)
    state: str = Field(default='', max_length=128)
    code: str = Field(default='', max_length=16384)
    document: str = Field(default='', max_length=36)


def origin_for(provider):
    if provider in {'claude', 'openai'}:
        from shared.chat_clients import ChatClientStore
        from shared.chat_providers import public_origin
        row = next((item for item in ChatClientStore().clients() if item['provider'] == provider), None)
        if not row or not row['enabled'] or not row.get('runtime_ready'):
            raise ValueError('Connection is not ready')
        origin = public_origin(row['public_origin'])
    elif provider == 'direct':
        from shared.direct_mcp import DirectMcpStore, origin as direct_origin
        current = DirectMcpStore().get()
        if not current['enabled'] or not current['ready']:
            raise ValueError('Direct access is not ready')
        origin = direct_origin()
    else:
        raise ValueError('Unknown provider')
    if not origin:
        raise ValueError('Connection is not configured')
    return origin


def complete_native(grant, principal):
    # Principal is verified approval authority, never the Windows file identity.
    from dataclasses import replace
    from uuid import uuid4
    from shared.audit_context import AuditContext
    from shared.audit_operations import call
    context = AuditContext.from_principal(replace(principal, audit_session_id=str(uuid4())))
    return call(context, 'identity.approve', grant.provider + ':' + grant.purpose,
                lambda: _complete_native(grant))


def _complete_native(grant):
    service = NativeStorageService()
    if grant.purpose == 'connector':
        result = service._exchange('POST', '/chat' + provider_path(grant.provider) + '/approve', {'code': grant.pending}, limit=4096)
    else:
        result = service._exchange('POST', '/documents/browser', {'operation': 'approve', 'code': grant.pending}, limit=4096)
    if result.get('approved') is not True:
        raise OidcAuthError('Native could not complete authorization.')


def authorization_service(provider, origin):
    bootstrap = IdentityBootstrapService.from_environment()
    state = bootstrap.get_state()
    if state.setup_required or state.identity_mode != 'local' or os.environ.get('MCP_IDENTITY_MODE', 'native_single_user') != 'native_single_user':
        raise OidcAuthError('Personal sign-in is not configured.')
    secret = os.environ['CONSOLE_OIDC_CLIENT_SECRET']
    from shared.public_urls import child_url
    public = origin + '/identity'
    if provider != 'direct':
        verify_public_issuer(public)
    client_id = provisioned_personal_client(provider, origin)
    repository = PersonalLoginRepository(os.environ['DATABASE_URL'], client_id=client_id,
        issuer=child_url(public, 'realms/rokorag'), callback_uri=origin + '/personal/callback')
    oidc = OidcAuthService(repository, keycloak_internal_url=os.environ.get('KEYCLOAK_URL', 'http://keycloak:8080'),
        keycloak_public_url=public, console_public_url=origin, client_secret=secret,
        client_id=client_id, callback_path='/personal/callback')
    return PersonalAuthorization(oidc, complete_native)


def dispatch(provider, action, data):
    origin = origin_for(provider)
    if data.origin != origin:
        raise PersonalRoutingError('The connection address changed. Start sign-in again.')
    service = authorization_service(provider, origin)
    if action == 'callback':
        grant = service.finish(data.cookie, data.state, data.code)
        response = RedirectResponse(origin + grant.return_to, status_code=303, headers=HEADERS)
        response.delete_cookie(COOKIE, path='/', secure=True, httponly=True, samesite='lax')
        return response
    if action == 'authorize':
        # Native/OpenIddict validates registration, resource, scopes, callback and
        # PKCE before a pending request can be bound to this login transaction.
        if 'approval' in parse_qs(data.query):
            raise OidcAuthError('Start a new connector authorization.')
        result = NativeStorageService()._exchange('POST', '/chat' + provider_path(provider) + '/oauth',
            {'operation': 'authorize', 'body': data.query}, limit=65536)
        location = result.get('location', '')
        target = urlsplit(location)
        if result.get('status') != 302 or target.scheme or target.netloc or target.path != '/oauth/authorize' or target.fragment:
            raise OidcAuthError('The connector authorization request was rejected.')
        pending = parse_qs(target.query).get('approval', [])
        if len(pending) != 1 or not re.fullmatch('[0-9A-F]{32}', pending[0]):
            raise OidcAuthError('Native did not create an authorization request.')
        grant = PersonalGrant('connector', provider, pending[0], location)
        browser_session = None
    elif action == 'document':
        document = str(UUID(data.document))
        result = NativeStorageService()._exchange('POST', '/documents/browser',
            {'operation': 'begin', 'origin': origin, 'document': document}, limit=65536)
        pending, browser_session = result.get('approval', ''), result.get('session', '')
        if not re.fullmatch('[0-9A-F]{32}', pending) or not re.fullmatch('[0-9A-F]{64}', browser_session):
            raise OidcAuthError('Native did not create a browser session.')
        grant = PersonalGrant('document', provider, pending, '/d/' + document)
    else:
        raise ValueError('Unknown login action')
    start = service.begin(grant)
    response = RedirectResponse(start.authorization_url, status_code=303, headers=HEADERS)
    response.set_cookie(COOKIE, start.transaction_token, max_age=300, path='/', secure=True, httponly=True, samesite='lax')
    if browser_session:
        response.set_cookie('__Host-rokorag_documents', browser_session, max_age=7 * 86400, path='/',
                            secure=True, httponly=True, samesite='lax')
    return response


@router.post('/personal/{provider}/{action}')
def personal_login(provider: str, action: str, data: LoginRequest, request: Request):
    try:
        return dispatch(provider, action, data)
    except PersonalRoutingError:
        import logging
        from uuid import uuid4
        reference = uuid4().hex
        logging.getLogger(__name__).exception('Personal login routing failed provider=%s action=%s reference=%s', provider, action, reference)
        return HTMLResponse('<!doctype html><title>Finish RokoRAG sign-in setup</title>'
            '<h1>Sign-in is unavailable</h1><p>RokoRAG could not verify sign-in through this connection. '
            'In Console, open Chat clients and check sign-in for this connection. '
            'No address change or new Cloudflare tunnel is required.</p><p>Diagnostic reference: ' + reference + '</p>',
            status_code=503, headers=HEADERS)
    except (OidcAuthError, IdentityBootstrapError, NativeStorageError, ModelSourceError, OSError, ValueError, KeyError):
        # Never echo codes, provider errors, tokens or internal addresses.
        return HTMLResponse('<!doctype html><title>Sign-in could not be completed</title>'
            '<h1>Sign-in could not be completed</h1><p>Start the connection again, or reopen your document link. '
            'If this continues, check that your account can authorize Personal access and that Native is available.</p>',
            status_code=403, headers=HEADERS)
