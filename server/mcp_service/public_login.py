"""Reject internal navigation at the remote login response boundary."""
from html.parser import HTMLParser
from urllib.parse import urlsplit

from shared.chat_providers import public_origin


def check_url(value, expected_origin=None):
    if not isinstance(value, str) or '\\' in value or any(ord(c) < 32 for c in value):
        raise ValueError('Invalid public login URL')
    target = urlsplit(value)
    if target.scheme or target.netloc:
        public_origin(f'{target.scheme}://{target.netloc}')
        if expected_origin and f'{target.scheme}://{target.netloc}' != expected_origin:
            raise ValueError('Unexpected login origin')


def check_discovery(data, expected_issuer=None):
    issuer = data['issuer']
    if expected_issuer is not None and issuer != expected_issuer:
        raise ValueError('Unexpected connection issuer')
    check_url(issuer)
    if not issuer.startswith('https://') or not issuer.endswith('/identity/realms/rokorag'):
        raise ValueError('Invalid public issuer')
    if data.get('authorization_endpoint') != issuer + '/protocol/openid-connect/auth':
        raise ValueError('Unexpected authorization endpoint')
    check_metadata(data)


def check_metadata(data):
    for key, value in data.items():
        if key == 'issuer' or key.endswith(('_endpoint', '_uri')):
            check_url(value)
            if not value.startswith('https://'):
                raise ValueError('Discovery requires absolute public URLs')


class LoginPage(HTMLParser):
    def __init__(self, expected_origin=None):
        super().__init__()
        self.expected_origin = expected_origin

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in {'href', 'src', 'action', 'formaction'} and value:
                check_url(value, self.expected_origin)


def check_response(headers, body, expected_origin=None):
    if headers.get('location'):
        check_url(headers['location'], expected_origin)
    if 'text/html' in headers.get('content-type', ''):
        LoginPage(expected_origin).feed(body.decode('utf-8'))
