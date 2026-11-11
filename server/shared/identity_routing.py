"""Headers for private Keycloak requests, derived only from configured URLs."""
from urllib.parse import urlsplit


def proxy_headers(public_url):
    from shared.public_urls import normalize
    target = urlsplit(normalize('KEYCLOAK_PUBLIC_URL', public_url))
    return {'Host': target.netloc, 'X-Forwarded-Host': target.netloc,
            'X-Forwarded-Proto': target.scheme,
            'X-Forwarded-Port': str(target.port or (443 if target.scheme == 'https' else 80)),
            'X-Forwarded-Prefix': target.path.rstrip('/')}


def require_connection_host(request, origin):
    """Public relays have one configured origin; browser headers cannot select another."""
    expected = urlsplit(origin).netloc.lower()
    for name in ('host', 'x-forwarded-host'):
        values = request.headers.getlist(name)
        if (name == 'host' and not values) or len(values) > 1:
            raise ValueError('Invalid connection host')
        if values and values[0].lower() not in {expected, expected + ':443' if ':' not in expected else expected}:
            raise ValueError('Unexpected connection host')
    if request.headers.get('forwarded'):
        raise ValueError('Unsupported forwarded host')
    if request.headers.get('x-forwarded-proto', 'https') != 'https':
        raise ValueError('HTTPS connection required')
