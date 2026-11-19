"""Only the login surface, never Keycloak administration, crosses a tunnel."""
import pytest

from mcp_service.identity_proxy import allowed_path
from mcp_service.public_login import check_discovery, check_response


@pytest.mark.parametrize('address', ['http://keycloak:8080', 'https://192.168.13.8',
    'https://127.0.0.1', 'https://localhost', 'https://[::1]', '//192.168.13.8', 'https://server.local'])
def test_internal_redirects_and_login_form_targets_are_rejected(address):
    """
    GIVEN personal identity proxy with the supplied address cases.
    WHEN pytest.raises() runs.
    THEN internal redirects and login form targets are rejected.
    """
    with pytest.raises(ValueError):
        check_response({'location': address + '/identity/login'}, b'')
    with pytest.raises(ValueError):
        check_response({'content-type': 'text/html'}, f'<form action="{address}/identity/login">'.encode())


def test_public_and_relative_login_targets_are_preserved():
    """
    GIVEN the personal identity proxy fixtures used by this case.
    WHEN check_response() runs.
    THEN public and relative login targets are preserved.
    """
    for target in ('https://chat.example.com/personal/callback?code=opaque', '/identity/login-actions/authenticate'):
        check_response({'location': target}, b'')
        check_response({'content-type': 'text/html'}, f'<form action="{target}">'.encode())


@pytest.mark.parametrize('field', ['issuer', 'authorization_endpoint', 'token_endpoint', 'jwks_uri'])
def test_discovery_cannot_advertise_internal_endpoints(field):
    """
    GIVEN personal identity proxy with the supplied field cases.
    WHEN pytest.raises() runs.
    THEN discovery cannot advertise internal endpoints.
    """
    issuer = 'https://chat.example.com/identity/realms/rokorag'
    data = {'issuer': issuer, 'authorization_endpoint': issuer + '/protocol/openid-connect/auth'}
    data[field] = 'https://192.168.13.8/identity/realms/rokorag'
    with pytest.raises(ValueError):
        check_discovery(data)


@pytest.mark.parametrize('internal', [False, True])
def test_tunnel_proxy_checks_keycloak_before_serving_login(internal):
    """
    GIVEN personal identity proxy with the supplied internal cases.
    WHEN the client sends GET /identity/realms/rokorag/protocol/openid-connect/auth.
    THEN response.status_code equals 503 if internal else 200 and '192.168.13.8' is
      absent from response.text.
    """
    import httpx
    from types import SimpleNamespace
    from unittest.mock import patch
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient
    from mcp_service.identity_proxy import add_routes
    routes, requests = [], []

    def route(path, methods):
        def register(endpoint):
            routes.append(Route(path, endpoint, methods=methods))
        return register

    issuer = ('https://192.168.13.8' if internal else 'https://chat.example.com') + '/identity/realms/rokorag'
    def upstream(request):
        requests.append(request.url.path)
        if request.url.path.endswith('openid-configuration'):
            return httpx.Response(200, json={'issuer': issuer, 'authorization_endpoint': issuer + '/protocol/openid-connect/auth'})
        return httpx.Response(200, text='<form action="/identity/realms/rokorag/login-actions/authenticate"></form>', headers={'content-type': 'text/html'})

    client_type = httpx.AsyncClient
    add_routes(SimpleNamespace(custom_route=route), SimpleNamespace(issuer='https://chat.example.com'))
    with patch('mcp_service.identity_proxy.httpx.AsyncClient', side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(upstream), **kwargs)):
        response = TestClient(Starlette(routes=routes), base_url='https://chat.example.com').get('/identity/realms/rokorag/protocol/openid-connect/auth')
    assert response.status_code == (503 if internal else 200)
    assert '192.168.13.8' not in response.text
    assert len(requests) == (1 if internal else 2)


@pytest.mark.parametrize('provider', ['claude', 'openai'])
@pytest.mark.parametrize('operation', ['metadata', 'resource', 'personal', 'document'])
def test_remote_boundaries_do_not_forward_internal_addresses(provider, operation):
    """
    GIVEN personal identity proxy with the supplied provider, operation cases.
    WHEN client.get() runs.
    THEN response.status_code appears in (502, 503) and 'location' is absent from
      response.headers.
    """
    import httpx
    from unittest.mock import patch
    from starlette.testclient import TestClient
    from mcp_service.config import Settings
    from mcp_service.server import create_server

    settings = Settings('http://backend', issuer='https://chat.example.com', provider=provider)
    app = create_server(settings).streamable_http_app()
    internal = 'https://192.168.13.8/identity'
    paths = {'metadata': '/.well-known/oauth-authorization-server',
             'resource': '/.well-known/oauth-protected-resource/mcp',
             'personal': '/personal/authorize', 'document': '/d/11111111-1111-1111-1111-111111111111'}
    def upstream(request):
        if operation == 'metadata':
            return httpx.Response(200, json={'issuer': settings.issuer, 'authorization_endpoint': internal})
        if operation == 'resource':
            return httpx.Response(200, json={'resource': settings.resource, 'authorization_servers': [internal]})
        return httpx.Response(303, headers={'location': internal})

    client_type = httpx.AsyncClient
    with TestClient(app, base_url=settings.issuer) as client, patch('httpx.AsyncClient', side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(upstream), **kwargs)):
        response = client.get(paths[operation], follow_redirects=False)
    assert response.status_code in (502, 503)
    assert 'location' not in response.headers
    assert '192.168.13.8' not in response.text


@pytest.mark.parametrize('provider', ['claude', 'openai'])
def test_remote_citations_do_not_use_internal_override(provider):
    """
    GIVEN personal identity proxy with the supplied provider cases.
    WHEN citation_origin() runs.
    THEN citation_origin() is None.
    """
    from unittest.mock import patch
    from app.services.source_document_service import citation_origin
    with patch('app.services.source_document_service.SourceDocumentSettings') as settings, patch('app.services.source_document_service.browser', return_value={'supported': True}):
        settings.return_value.get.return_value = {'enabled': True, 'effective_origin': 'https://192.168.13.8'}
        assert citation_origin(provider) is None


@pytest.mark.parametrize('path', [
    'resources/theme/login.css',
    'realms/rokorag/login-actions/authenticate',
    'realms/rokorag/protocol/openid-connect/auth',
    'realms/rokorag/protocol/openid-connect/certs',
    'realms/rokorag/.well-known/openid-configuration',
])
def test_login_routes_are_available(path):
    """
    GIVEN personal identity proxy with the supplied path cases.
    WHEN allowed_path() runs.
    THEN login routes are available.
    """
    assert allowed_path(path)


@pytest.mark.parametrize('path', [
    'admin/realms/rokorag', 'realms/master/protocol/openid-connect/auth',
    'realms/rokorag/protocol/openid-connect/token', 'realms/rokorag/account',
    'resources/../admin', 'resources/%2e%2e/admin', 'resources//admin',
    'resources/..\\admin', '/resources/style.css',
])
def test_management_and_path_bypasses_are_rejected(path):
    """
    GIVEN personal identity proxy with the supplied path cases.
    WHEN allowed_path() runs.
    THEN management and path bypasses are rejected.
    """
    assert not allowed_path(path)
