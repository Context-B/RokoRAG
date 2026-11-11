# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Fixed chat-provider routing and public OAuth response boundaries."""
import ipaddress
import re
from urllib.parse import urlsplit


def provider_path(provider):
    if provider not in {'openai', 'claude', 'direct'}:
        raise ValueError('Unknown chat provider')
    return '/' + provider if provider != 'openai' else ''


def public_origin(value):
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError('The public address must be an HTTPS origin without whitespace')
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.port not in {None, 443}
            or parsed.path not in {'', '/'} or parsed.query or parsed.fragment
            or not re.fullmatch(r'[a-zA-Z0-9.-]+', parsed.hostname)
            or '.' not in parsed.hostname or parsed.hostname.endswith(('.localhost', '.invalid', '.local', '.internal', '.lan', '.home', '.localdomain'))):
        raise ValueError('The public address must be a public HTTPS hostname without a path')
    try:
        ipaddress.ip_address(parsed.hostname)
    except ValueError:
        return value.rstrip('/')
    raise ValueError('The public address requires a DNS hostname')


def authorization_response(value, origin, callbacks=None, provider='claude'):
    """Only render bounded Native authorization output; never follow redirects."""
    from starlette.responses import Response
    status, body, location = value.get('status'), value.get('text'), value.get('location')
    if (type(status) is not int or status not in {200, 302, 303, 400, 401, 403, 429}
            or not isinstance(body, str) or len(body.encode('utf-8')) > 32768):
        raise ValueError('Invalid authorization response')
    headers = {'Cache-Control': 'no-store', 'Pragma': 'no-cache',
               'Referrer-Policy': 'no-referrer',
               'Content-Security-Policy': "default-src 'none'; form-action 'self'; frame-ancestors 'none'",
               'X-Content-Type-Options': 'nosniff'}
    if status in {302, 303}:
        if not isinstance(location, str) or any(ord(c) < 32 for c in location):
            raise ValueError('Invalid authorization redirect')
        target = urlsplit(location)
        if location.startswith('/oauth/authorize?'):
            location = origin.rstrip('/') + location
        elif callbacks is not None:
            from shared.direct_mcp import callback_matches
            clean = target._replace(query='', fragment='').geturl()
            if target.fragment or not any(callback_matches(c['uri'], clean, c.get('variablePort', False)) for c in callbacks):
                raise ValueError('Invalid authorization callback')
        else:
            valid_path = (target.path == '/connector_platform_oauth_redirect' or
                re.fullmatch(r'/connector/oauth/[A-Za-z0-9_-]+', target.path)) if provider == 'openai' else (
                target.path == '/api/mcp/auth_callback')
            if (target.scheme != 'https' or target.netloc != ('chatgpt.com' if provider == 'openai' else 'claude.ai')
                    or target.fragment or not valid_path):
                raise ValueError('Invalid authorization callback')
        headers['Location'] = location
    elif location is not None:
        raise ValueError('Unexpected authorization redirect')
    content_type = value.get('contentType')
    if content_type not in {'text/html', 'text/plain', 'application/json'}:
        raise ValueError('Invalid authorization content type')
    nonce = value.get('scriptNonce')
    if nonce is not None:
        if status != 200 or content_type != 'text/html' or not isinstance(nonce, str) or not re.fullmatch(r'[0-9A-F]{32}', nonce):
            raise ValueError('Invalid approval script nonce')
        headers['Content-Security-Policy'] += "; script-src 'nonce-" + nonce + "'"
    return Response(body, status_code=status, media_type=content_type, headers=headers)
