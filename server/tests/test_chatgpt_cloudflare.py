"""ChatGPT requires a finalized Cloudflare route before public OAuth runs."""
from unittest.mock import Mock, patch

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.api.routes.chat_oauth import router
from console import chat_clients
from mcp_service.config import Settings
from mcp_service.server import create_server
from mcp_service.oauth import public_chatgpt
from shared.chat_clients import CLOUDFLARE_ENDPOINT, ChatClientStore
from shared.chat_providers import authorization_response
from shared.openai_runtime import publish, read, resolve
from shared.model_sources import ModelSourceError


ORIGIN = 'https://chatgpt.example.com'


def test_public_runtime_uses_saved_origin_and_expires_closed(tmp_path):
    """
    GIVEN the ChatGPT cloudflare case configured with connection and defaults.
    WHEN resolve() runs.
    THEN public runtime uses saved origin and expires closed.
    """
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = ('client-id', 4, True, ORIGIN)
    defaults = {'mode': 'native_single_user', 'issuer': 'https://pending.invalid',
                'tunnelResource': '', 'redirectUri': '', 'publicOAuth': False}
    desired, identity = resolve(connection, defaults.copy(), True)
    assert identity == ('client-id', 4)
    assert (desired['issuer'], desired['tunnelResource'], desired['redirectUri'], desired['publicOAuth']) == (ORIGIN, '', '', True)
    path = tmp_path / 'openai.json'
    publish(path, desired, identity)
    assert read(path) == {'mode': 'cloudflare', 'origin': ORIGIN}
    publish(path)
    assert read(path)['mode'] == 'waiting'
    connection.execute.return_value.fetchone.return_value = None
    missing, identity = resolve(connection, defaults.copy(), True)
    assert missing['mode'] == 'disabled' and missing['publicOAuth'] is False and identity is None
    publish(path, missing, identity)
    assert read(path)['mode'] == 'waiting'


def test_chatgpt_cloudflare_row_and_callback_validation():
    """
    GIVEN the ChatGPT cloudflare fixtures used by this case.
    WHEN ChatClientStore.validate() runs.
    THEN row['tunnel_id'] equals '70d7daea-ec45-4e70-aa0e-0c7ae6175ab2' and row['name']
      equals 'ChatGPT'.
    """
    row = ChatClientStore.validate({'id': 'b3f799b4-fad6-4df1-a761-f98352cfca4f',
        'name': ' ChatGPT ', 'tunnel_id': ' 70d7daea-ec45-4e70-aa0e-0c7ae6175ab2 ',
        'credential_id': '26ca6362-c760-4df8-bd08-e8544d917c55',
        'credential_endpoint': CLOUDFLARE_ENDPOINT, 'provider': 'openai', 'public_origin': ORIGIN})
    assert row['tunnel_id'] == '70d7daea-ec45-4e70-aa0e-0c7ae6175ab2'
    assert row['name'] == 'ChatGPT'
    try:
        ChatClientStore.validate(dict(row, tunnel_id='tunnel_old', credential_endpoint='https://api.openai.com'))
    except ModelSourceError:
        pass
    else:
        raise AssertionError('Legacy OpenAI tunnel accepted')
    value = {'status': 302, 'text': '', 'contentType': 'text/plain',
             'location': 'https://chatgpt.com/connector/oauth/abc?code=secret'}
    assert authorization_response(value, ORIGIN, provider='openai').headers['location'] == value['location']
    for location in ('https://evil.example/connector/oauth/abc?code=secret',
                     'https://chatgpt.com/connector/oauth/abc#fragment'):
        try:
            authorization_response(dict(value, location=location), ORIGIN, provider='openai')
        except ValueError:
            pass
        else:
            raise AssertionError('Unexpected callback accepted')


def test_chatgpt_public_transport_requires_runtime_lease():
    """
    GIVEN the ChatGPT cloudflare fixtures used by this case.
    WHEN public_chatgpt() runs.
    THEN ChatGPT public transport requires runtime lease.
    """
    assert public_chatgpt(Settings('http://rokorag', issuer=ORIGIN))
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        assert client.post('/api/v1/chat/oauth/authorize').status_code == 404


def test_public_mcp_discovery_and_browser_authorization_use_cloudflare_origin():
    """
    GIVEN the ChatGPT cloudflare case configured with real client and app.
    WHEN the client sends GET /mcp.
    THEN the expected value appears in client.get('/mcp').headers['www-authenticate']
      and the expected value equals [ORIGIN].
    """
    from mcp_service import oauth
    real_client = httpx.AsyncClient
    def backend(request):
        if request.url.path == '/personal/mode':
            return httpx.Response(200, json={'personal': True})
        if request.url.path == '/personal/openai/authorize':
            return httpx.Response(303, headers={'Location': ORIGIN + '/identity/realms/rokorag/protocol/openid-connect/auth',
                                               'Referrer-Policy': 'no-referrer'})
        if request.url.path.endswith('/resource'):
            return httpx.Response(200, json={'resource': ORIGIN + '/mcp',
                'authorization_servers': [ORIGIN], 'scopes_supported': ['rokorag.search']})
        if request.url.path.endswith('/metadata'):
            return httpx.Response(200, json={'issuer': ORIGIN,
                'authorization_endpoint': ORIGIN + '/oauth/authorize'})
        return httpx.Response(200, json={'status': 200, 'text': 'Authorize',
            'contentType': 'text/html', 'location': None})
    settings = Settings('http://rokorag', issuer=ORIGIN)
    app = create_server(settings).streamable_http_app()
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        assert f'resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp"' in client.get('/mcp').headers['www-authenticate']
        with patch.object(oauth.httpx, 'AsyncClient', side_effect=lambda **kw: real_client(transport=httpx.MockTransport(backend), **kw)):
            assert client.get('/.well-known/oauth-protected-resource/mcp').json()['authorization_servers'] == [ORIGIN]
            metadata = client.get('/.well-known/oauth-authorization-server').json()
            assert metadata['token_endpoint'] == ORIGIN + '/oauth/token'
            assert metadata['registration_endpoint'] == ORIGIN + '/oauth/register'
            response = client.get('/oauth/authorize?client_id=test')
            assert response.status_code == 303
            assert response.headers['location'] == ORIGIN + '/identity/realms/rokorag/protocol/openid-connect/auth'
            assert response.headers['referrer-policy'] == 'no-referrer'


def test_add_chatgpt_opens_cloudflare_wizard():
    """
    GIVEN the ChatGPT cloudflare case configured with app.
    WHEN the client sends GET /admin/chat-clients/new?provider=openai&method=cloudflare.
    THEN page.status_code equals 200 and the expected text appears in page.text.
    """
    app = FastAPI()
    app.include_router(chat_clients.router)
    with patch.object(chat_clients, 'ChatClientStore') as store:
        store.return_value.clients.return_value = []
        with TestClient(app) as client:
            page = client.get('/admin/chat-clients/new?provider=openai&method=cloudflare')
    assert page.status_code == 200
    assert 'ChatGPT Web or Desktop App through Cloudflare tunnel' in page.text
    assert 'name="provider" value="openai"' in page.text
