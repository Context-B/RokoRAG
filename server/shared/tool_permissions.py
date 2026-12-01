"""Console gateway policy for the pinned SigNoz v0.138 browser client.

request_path validates forwarded URIs. The read and write predicates classify
normalized paths and HTTP methods without performing I/O.
"""
import re
from urllib.parse import urlsplit, unquote

SIGNOZ_GET = {
    '/api/v1/version', '/api/v1/health', '/api/v1/features', '/api/v2/features',
    '/api/v1/global/config', '/api/v2/users/me', '/api/v2/orgs/me',
    '/api/v1/user/preferences', '/api/v1/org/preferences',
    '/api/v1/fields/keys', '/api/v1/fields/values',
    '/api/v1/logs', '/api/v1/logs/fields', '/api/v1/logs/aggregate',
    '/api/v1/services/list', '/api/v1/dashboards', '/api/v1/explorer/views',
    '/api/v1/query', '/api/v1/query_range', '/api/v1/usage', '/api/v1/disks',
    '/api/v1/orgs/me/filters', '/api/v3/licenses', '/api/v3/licenses/active',
}
SIGNOZ_POST_READ = {
    '/api/v1/authz/check',  # The browser queries its permissions before opening the explorer.
    '/api/v3/query_range', '/api/v3/query_range/format', '/api/v4/query_range',
    '/api/v5/query_range', '/api/v5/query_range/preview', '/api/v5/substitute_vars',
    '/api/v2/variables/query', '/api/v1/query_filter/analyze',
    '/api/v1/services', '/api/v2/services', '/api/v1/listErrors', '/api/v1/countErrors',
    '/api/v1/dependency_graph', '/api/v3/auto_complete/attribute_values',
}


def request_path(uri: str) -> str | None:
    parts = urlsplit(uri)
    path = parts.path
    if (parts.scheme or parts.netloc or not path.startswith('/') or '\\' in path
            or unquote(path) != path or '//' in path
            or any(segment in {'.', '..'} for segment in path.split('/'))
            or any(ord(c) < 32 for c in uri)):
        return None
    return path


def signoz_read_allowed(method: str, path: str) -> bool:
    """Return whether the forwarded method and validated, prefix-free path identify a read operation."""
    if method == 'POST':
        return path in SIGNOZ_POST_READ
    if method not in {'GET', 'HEAD'}:
        return False
    if path in SIGNOZ_GET:
        return True
    return bool(re.fullmatch(
        r'/(?:logs(?:/logs-explorer)?|logs-explorer(?:/live)?|logs-save-views|traces(?:/traces-explorer)?|services|dashboard|dashboards|settings|login)?/?'
        r'|/(?:static|assets|css)/[A-Za-z0-9_./-]+\.(?:js|css|woff2?|svg|png|ico)'
        # Locale assets have one language-tag directory and two known filenames.
        r'|/locales/[A-Za-z]+(?:-[A-Za-z0-9]+)*/(?:translation|titles)\.json'
        r'|/(?:favicon\.ico|manifest\.json)'
        r'|/api/v[34]/(?:autocomplete/(?:aggregate_attributes|attribute_keys|attribute_values)|filter_suggestions|query_progress)'
        r'|/api/v1/(?:dashboards|explorer/views|traces)/[A-Za-z0-9-]+'
        r'|/api/v1/orgs/me/filters/(?:logs|traces|metrics)', path))


def signoz_write_allowed(method: str, path: str) -> bool:
    # Identity and authentication configuration belongs to Keycloak, not SigNoz.
    return bool(re.fullmatch(
        r'/api/v1/(?:dashboards|explorer/views|rules)(?:/[A-Za-z0-9-]+)?'
        r'|/api/v[12]/settings/(?:ttl|apdex)'
        r'|/api/v1/orgs/me/filters'
        r'|/api/v1/(?:user|org)/preferences/[A-Za-z0-9_-]+', path)) and method in {'POST', 'PUT', 'PATCH', 'DELETE'}
