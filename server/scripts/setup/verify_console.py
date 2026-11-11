"""Verify the configured browser URL before setup reports success."""
import json
import sys
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def verify(config, *, opener=urlopen):
    from shared.public_urls import settings_for
    url = settings_for(config)['CONSOLE_PUBLIC_URL']
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Configure a valid CONSOLE_PUBLIC_URL before completing setup.')
    print(f'Checking browser access: {url} (timeout: 15s)...', flush=True)
    try:
        options = {}
        if config.get('ingress') and opener is urlopen:
            from scripts.deployment.ingress_render import directory
            trust = directory(config) / 'trust' / 'bundle.pem'
            if trust.exists():
                options['context'] = ssl.create_default_context(cafile=str(trust))
        # Follow redirects: this also checks reachability of the advertised login URL.
        with opener(Request(url, headers={'User-Agent': 'RokoRAG-Setup'}), timeout=15, **options) as response:
            if response.status != 200:
                raise ValueError(f'Console returned HTTP {response.status}.')
    except HTTPError as error:
        raise ValueError(f'Console URL {url} returned HTTP {error.code}. Check ingress and authentication configuration; rerun setup after correcting it.') from None
    except (OSError, URLError) as error:
        raise ValueError(f'Cannot reach Console URL {url} from the Docker host ({type(error).__name__}). Check DNS, ingress, firewall, and HTTPS trust; application data is preserved.') from None
    print('Console URL responded successfully. Open it in your browser to sign in.', flush=True)


if __name__ == '__main__':
    try:
        with open(sys.argv[1], encoding='utf-8-sig') as source:
            verify(json.load(source))
    except (ValueError, OSError, KeyError) as error:
        print(f'Installation verification failed: {error}', file=sys.stderr)
        sys.exit(1)
