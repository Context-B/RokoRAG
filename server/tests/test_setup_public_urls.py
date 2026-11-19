import json

import pytest

from scripts.setup.public_urls import configure, validate_host


def test_public_urls_preserve_internal_and_custom_addresses(tmp_path):
    """
    GIVEN the setup public URLs case configured with path.
    WHEN configure() runs.
    THEN settings['CONSOLE_PUBLIC_URL'] equals 'http://ubrr:28010' and
      settings['TRAEFIK_DASHBOARD_PUBLIC_URL'] equals 'http://ubrr:18081/dashboard/'.
    """
    path = tmp_path / 'settings.json'
    path.write_text(json.dumps({'settings': {
        'CONSOLE_PUBLIC_URL': 'http://localhost:18010',
        'CONSOLE_HOST_PORT': '28010',
        'TRAEFIK_DASHBOARD_PUBLIC_URL': 'http://localhost:18081/dashboard/',
        'KEYCLOAK_PUBLIC_URL': 'https://identity.example.com/auth',
        'OAUTH2_PROXY_PUBLIC_URL': 'http://localhost:18080',
        'KEYCLOAK_URL': 'http://keycloak:8080',
    }}))
    configure(path, prompt=lambda _: 'ubrr')
    settings = json.loads(path.read_text())['settings']
    assert settings['CONSOLE_PUBLIC_URL'] == 'http://ubrr:28010'
    assert settings['TRAEFIK_DASHBOARD_PUBLIC_URL'] == 'http://ubrr:18081/dashboard/'
    assert settings['KEYCLOAK_PUBLIC_URL'] == 'https://identity.example.com/auth'
    assert settings['OAUTH2_PROXY_PUBLIC_URL'] == 'http://ubrr:18080'
    assert settings['KEYCLOAK_URL'] == 'http://keycloak:8080'
    before = path.read_bytes()
    configure(path, prompt=lambda _: '')
    assert path.read_bytes() == before
    configure(path, prompt=lambda _: '192.168.13.8')
    updated = json.loads(path.read_text())['settings']
    assert updated['CONSOLE_PUBLIC_URL'] == 'http://192.168.13.8:28010'
    assert updated['OAUTH2_PROXY_PUBLIC_URL'] == 'http://192.168.13.8:18080'
    assert updated['KEYCLOAK_PUBLIC_URL'] == 'https://identity.example.com/auth'
    assert updated['KEYCLOAK_URL'] == 'http://keycloak:8080'


@pytest.mark.parametrize('host', ['http://ubrr', 'ubrr:18010', '', 'host/path', '-host', 'user@host'])
def test_reject_invalid_host(host):
    """
    GIVEN setup public URLs with the supplied host cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    with pytest.raises(ValueError):
        validate_host(host)


def test_ipv6_public_host(tmp_path):
    """
    GIVEN the setup public URLs case configured with path.
    WHEN path.read_text() runs.
    THEN the expected value equals 'http://[2001:db8::1]:18010'.
    """
    path = tmp_path / 'settings.json'
    path.write_text(json.dumps({'settings': {'CONSOLE_PUBLIC_URL': 'http://localhost:18010'}}))
    configure(path, '2001:db8::1')
    assert json.loads(path.read_text())['settings']['CONSOLE_PUBLIC_URL'] == 'http://[2001:db8::1]:18010'
