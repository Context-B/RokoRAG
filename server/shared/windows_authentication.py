# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Deployment settings for Native's separate Windows-to-MCP token endpoint.

Paths refer to the Windows Native machine, not the Linux deployment filesystem.
No private keys, Windows passwords, or issued access tokens belong in these settings.
"""
import ipaddress
from pathlib import PureWindowsPath
from urllib.parse import urlsplit


def windows_authentication(settings):
    url = settings.get('ROKORAG_WINDOWS_AUTH_URL', '')
    if not url:
        return None
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path != '/auth/windows/token'
            or parsed.query or parsed.fragment or any(c.isspace() for c in url)):
        raise ValueError('ROKORAG_WINDOWS_AUTH_URL must be an HTTPS /auth/windows/token URL')
    parsed.port
    provider = settings.get('ROKORAG_WINDOWS_AUTH_PROVIDER', 'direct')
    if provider not in {'claude', 'direct'}:
        raise ValueError('ROKORAG_WINDOWS_AUTH_PROVIDER must be claude or direct')
    bind = settings.get('ROKORAG_WINDOWS_AUTH_BIND', '0.0.0.0')
    ipaddress.ip_address(bind)
    port = int(settings.get('ROKORAG_WINDOWS_AUTH_PORT', '7451'))
    if not 1024 <= port <= 65535:
        raise ValueError('Windows authentication port must be between 1024 and 65535')
    certificate = settings.get('ROKORAG_WINDOWS_AUTH_CERTIFICATE', '')
    key = settings.get('ROKORAG_WINDOWS_AUTH_KEY', '')
    if not all(PureWindowsPath(p).is_absolute() for p in (certificate, key)):
        raise ValueError('Windows authentication requires absolute Native certificate and key paths')
    return provider, dict(publicUrl=url, bindAddress=bind, port=port,
                         certificatePath=certificate, privateKeyPath=key)
