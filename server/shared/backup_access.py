"""Browser address for Databasus's dedicated HTTPS web root."""
from urllib.parse import urlsplit

from shared.public_urls import normalize


def backup_port(value='8445'):
    try:
        port = int(value)
    except (ValueError, TypeError):
        raise ValueError('BACKUPS_HTTPS_PORT must be a port from 1024 to 65535.') from None
    if not 1024 <= port <= 65535 or port in {8082, 8443}:
        raise ValueError('BACKUPS_HTTPS_PORT must be 1024–65535, excluding reserved ports 8082 and 8443.')
    return port


def backup_url(console_url, port='8445'):
    parsed = urlsplit(normalize('CONSOLE_PUBLIC_URL', console_url))
    if parsed.scheme != 'https':
        raise ValueError('Complete HTTPS setup to open Backups from the dashboard.')
    host = f'[{parsed.hostname}]' if ':' in parsed.hostname else parsed.hostname
    return f'https://{host}:{backup_port(port)}/'
