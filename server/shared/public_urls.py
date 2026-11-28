"""Canonical public service addresses; internal and connector endpoints are separate."""
import os
from urllib.parse import urlsplit, urlunsplit

from shared.bifrost_settings import canonical_settings, environment_value

URL_PATHS = {
    'CONSOLE_PUBLIC_URL': '',
    'KEYCLOAK_PUBLIC_URL': '/identity',
    'OAUTH2_PROXY_PUBLIC_URL': '',
    'SIGNOZ_PUBLIC_URL': '/logs/',
    'TRAEFIK_DASHBOARD_PUBLIC_URL': '/gateway/dashboard/',
    'BIFROST_PUBLIC_URL': '',
}
URL_LABELS = {
    'CONSOLE_PUBLIC_URL': 'Console and models',
    'KEYCLOAK_PUBLIC_URL': 'Identity',
    'SIGNOZ_PUBLIC_URL': 'Logs',
    'TRAEFIK_DASHBOARD_PUBLIC_URL': 'Gateway dashboard (if enabled)',
}
IDENTITY_ADMIN_PATH = 'admin/master/console/'


def normalize(name, value):
    if name not in URL_PATHS:
        raise ValueError('Unknown public service address: ' + name)
    value = value.strip()
    parsed = urlsplit(value)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or '\\' in value
            or any(c.isspace() or ord(c) < 32 for c in value)):
        raise ValueError(name + ' must be an absolute HTTP or HTTPS base URL without credentials, query or fragment.')
    try:
        parsed.port
    except ValueError:
        raise ValueError(name + ' has an invalid port.') from None
    path = parsed.path.rstrip('/')
    if URL_PATHS[name].endswith('/') and (path or parsed.path):
        path += '/'
    return urlunsplit(parsed._replace(path=path))


def child_url(base, path):
    """Append a relative endpoint without urljoin discarding a service base path."""
    if path.startswith(('/', '\\')) or '\\' in path or any(p in ('.', '..') for p in path.split('/')):
        raise ValueError('A service endpoint must be relative to its base URL.')
    parsed = urlsplit(path)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError('A service endpoint must be a relative path.')
    return base.rstrip('/') + '/' + path


def from_environment(name, environment=None):
    """Normalize a public address from a supplied environment or the process."""
    environment = os.environ if environment is None else environment
    if name == 'BIFROST_PUBLIC_URL':
        return normalize(name, environment_value(name, environment=environment))
    return normalize(name, environment.get(name, ''))


def public_urls(profile):
    from shared.ingress import validate
    profile = validate(profile)
    host = profile['hostname']
    origin = 'https://' + (f'[{host}]' if ':' in host else host)
    if profile.get('port', 443) != 443:
        origin += f":{profile['port']}"
    urls = {name: normalize(name, origin + path) for name, path in URL_PATHS.items()}
    return urls


def settings_for(config):
    settings = canonical_settings(config['settings'])
    if config.get('ingress'):
        settings.update(public_urls(config['ingress']))
        settings['OAUTH2_PROXY_COOKIE_SECURE'] = 'true'
        settings['OAUTH2_PROXY_WHITELIST_DOMAINS'] = urlsplit(settings['CONSOLE_PUBLIC_URL']).netloc
    else:
        for name in URL_PATHS.keys() & settings.keys():
            settings[name] = normalize(name, settings[name])
    return settings


def persistent_configuration(config):
    """Store the managed origin once; retain explicit development addresses."""
    if not isinstance(config, dict) or 'settings' not in config or not isinstance(config['settings'], dict):
        return config
    settings = canonical_settings(config['settings'])
    if not config.get('ingress'):
        return dict(config, settings=settings)
    from shared.ingress import validate
    return dict(config, ingress=validate(config['ingress']),
                settings={k: v for k, v in settings.items() if k not in URL_PATHS})


def route_path(name):
    if name == 'TRAEFIK_DASHBOARD_PUBLIC_URL':
        return URL_PATHS[name].rstrip('/').rsplit('/', 1)[0]
    path = URL_PATHS[name].rstrip('/')
    return path or '/'


def route_rule(name):
    path = route_path(name)
    return 'PathPrefix(`/`)' if path == '/' else f'Path(`{path}`) || PathPrefix(`{path}/`)'


def logs_redirect():
    import re
    path = route_path('SIGNOZ_PUBLIC_URL')
    return {'redirectRegex': {'regex': r'^https?://([^/?]+)' + re.escape(path) + r'(\?.*)?$',
                             'replacement': 'https://${1}' + path + '/${2}', 'permanent': False}}
