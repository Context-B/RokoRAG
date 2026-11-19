from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from console.personal_login import COOKIE, LoginRequest, dispatch
from console.services.oidc_auth_service import OidcAuthError
from console.services.personal_authorization import PersonalGrant


@pytest.fixture
def broker():
    with patch('console.personal_login.origin_for', return_value='https://chat.example.test'), \
            patch('console.personal_login.authorization_service') as factory, \
            patch('console.personal_login.NativeStorageService') as native:
        service = factory.return_value
        service.begin.return_value = SimpleNamespace(authorization_url='https://login.example.test/authorize',
                                                     transaction_token='opaque-cookie')
        yield service, native.return_value


def test_authorize_validates_native_request_before_login(broker):
    """
    GIVEN the personal login case configured with pending and location.
    WHEN dispatch() runs.
    THEN response.status_code equals 303 and response.headers['location'] equals
      'https://login.example.test/authorize'.
    """
    service, native = broker
    pending = 'A' * 32
    location = '/oauth/authorize?client_id=client&approval=' + pending
    native._exchange.return_value = {'status': 302, 'location': location}
    response = dispatch('claude', 'authorize', LoginRequest(origin='https://chat.example.test', query='client_id=client'))
    assert response.status_code == 303
    assert response.headers['location'] == 'https://login.example.test/authorize'
    service.begin.assert_called_once_with(PersonalGrant('connector', 'claude', pending, location))
    assert COOKIE in response.headers['set-cookie']
    assert 'HttpOnly' in response.headers['set-cookie']
    assert 'Secure' in response.headers['set-cookie']
    assert 'opaque-cookie' not in response.headers['location']


@pytest.mark.parametrize('location', ['https://evil.test/oauth/authorize?approval=' + 'A' * 32,
                                     '//evil.test/oauth/authorize', '/oauth/authorize?approval=bad'])
def test_invalid_native_redirect_cannot_start_login(broker, location):
    """
    GIVEN personal login with the supplied location cases.
    WHEN pytest.raises() runs.
    THEN invalid native redirect cannot start login.
    """
    service, native = broker
    native._exchange.return_value = {'status': 302, 'location': location}
    with pytest.raises(OidcAuthError):
        dispatch('claude', 'authorize', LoginRequest(origin='https://chat.example.test', query='client_id=client'))
    service.begin.assert_not_called()


def test_document_login_keeps_both_browser_cookies(broker):
    """
    GIVEN the personal login case configured with document.
    WHEN response.headers.getlist() runs.
    THEN document login keeps both browser cookies.
    """
    service, native = broker
    native._exchange.return_value = {'approval': 'B' * 32, 'session': 'C' * 64}
    document = 'aaaaaaaa-1111-4444-8888-aaaaaaaaaaaa'
    response = dispatch('openai', 'document', LoginRequest(origin='https://chat.example.test', document=document))
    cookies = response.headers.getlist('set-cookie')
    assert len(cookies) == 2
    assert any('__Host-rokorag_documents=' in value for value in cookies)
    service.begin.assert_called_once_with(PersonalGrant('document', 'openai', 'B' * 32, '/d/' + document))


def test_callback_consumes_bound_login_and_returns_to_stored_document(broker):
    """
    GIVEN the personal login fixtures used by this case.
    WHEN dispatch() runs.
    THEN callback consumes bound login and returns to stored document.
    """
    service, native = broker
    service.finish.return_value = PersonalGrant('document', 'claude', 'B' * 32, '/d/document')
    response = dispatch('claude', 'callback', LoginRequest(origin='https://chat.example.test', cookie='cookie', state='state', code='code'))
    service.finish.assert_called_once_with('cookie', 'state', 'code')
    assert response.headers['location'] == 'https://chat.example.test/d/document'
    assert 'Max-Age=0' in response.headers['set-cookie']
    assert 'rokorag_console_session' not in response.headers['set-cookie']
    native._exchange.assert_not_called()
