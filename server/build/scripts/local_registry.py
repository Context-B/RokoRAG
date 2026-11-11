"""Noninteractive development registry lifecycle, shared by build and startup."""
import hashlib
import ipaddress
import json
import re

from scripts.deployment.registry_trust import HELPER_IMAGE, install_trust

NAME = 'rokorag-development-registry'
LABEL = 'io.rokorag.managed-development-registry'


def registry_host(docker, configured=None):
    if configured:
        host = configured
    else:
        # Discover the engine host's LAN/WSL address, not the Windows CLI address
        # or the helper container's bridge address. `route get` sends no traffic.
        route = docker('run', '--rm', '--network', 'host', HELPER_IMAGE,
                       'ip', '-4', 'route', 'get', '1.1.1.1', capture=True)
        match = re.search(r'\bsrc\s+(\d+\.\d+\.\d+\.\d+)', route)
        if not match:
            raise ValueError('Cannot determine the Docker host address. Set localRegistry.host in build/build.local.json.')
        host = match[1]
    if not isinstance(host, str) or not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', host):
        raise ValueError('localRegistry.host must be a lowercase DNS hostname or IPv4 address, without a port.')
    return host


def start_registry(docker, config):
    options = config.get('localRegistry') or {}
    port = options.get('port', 5001)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('localRegistry.port must be an integer from 1 to 65535.')
    host = registry_host(docker, options.get('host'))
    endpoint = f'{host}:{port}'
    print(f'Using local Docker registry https://{endpoint} (no registry configured).\n'
          'Registry images persist between builds. TLS and Docker trust are configured automatically.\n'
          'This development registry permits anonymous access on the Docker host; use it on a trusted development network.\n'
          'To use another registry, set imageRepositoryPrefix in build/build.local.json.\n'
          'To change this registry address/port, set localRegistry.host/localRegistry.port.', flush=True)
    names = docker('container', 'ls', '--all', '--filter', 'name=^/' + NAME + '$',
                   '--format', '{{.Names}}', capture=True).splitlines()
    existing = json.loads(docker('container', 'inspect', NAME, capture=True))[0] if NAME in names else None
    if existing and existing.get('Config', {}).get('Labels', {}).get(LABEL) != 'true':
        raise ValueError(f'Container {NAME} is not managed by this builder; choose another container name for it.')
    cert_volume = NAME + '-tls-' + hashlib.sha256(host.encode()).hexdigest()[:12]
    data_volume = NAME + '-data'
    for volume in (cert_volume, data_volume):
        docker('volume', 'create', volume, capture=True)
    try:
        ipaddress.IPv4Address(host)
        san = 'IP:' + host
    except ipaddress.AddressValueError:
        san = 'DNS:' + host
    generate = ('set -eu; apk add --no-cache openssl >/dev/null; umask 077; '
                'if [ ! -s /certs/registry.crt ] || [ ! -s /certs/registry.key ]; then '
                'openssl req -x509 -newkey rsa:3072 -nodes -days 3650 '
                '-keyout /certs/registry.key -out /certs/registry.crt '
                '-subj "/CN=$1" -addext "subjectAltName=$2"; fi; '
                'openssl x509 -checkend 0 -noout -in /certs/registry.crt >/dev/null; '
                'cat /certs/registry.crt')
    certificate = docker('run', '--rm', '-v', cert_volume + ':/certs', HELPER_IMAGE,
                         'sh', '-c', generate, 'registry-certificate', host, san, capture=True) + '\n'
    install_trust(docker, endpoint, certificate)
    expected_endpoint = existing and existing.get('Config', {}).get('Labels', {}).get(LABEL + '.endpoint')
    if existing and expected_endpoint != endpoint:
        docker('container', 'rm', '-f', NAME)  # Named data volume is retained.
        existing = None
    if existing:
        docker('container', 'start', NAME)
    else:
        docker('run', '-d', '--name', NAME, '--restart', 'unless-stopped',
               '--label', LABEL + '=true', '--label', LABEL + '.endpoint=' + endpoint,
               '-p', f'{port}:5000', '-v', data_volume + ':/var/lib/registry',
               '-v', cert_volume + ':/certs:ro',
               '-e', 'REGISTRY_HTTP_TLS_CERTIFICATE=/certs/registry.crt',
               '-e', 'REGISTRY_HTTP_TLS_KEY=/certs/registry.key', 'registry:3')
    # Verify TLS and /v2/ from the daemon's network before building large images.
    check = ('set -eu; apk add --no-cache curl >/dev/null; n=0; '
             'until curl --connect-timeout 2 --max-time 3 -fsS -o /dev/null --cacert /certs/registry.crt '
             '"https://$1/v2/"; do n=$((n+1)); [ "$n" -lt 15 ] || exit 1; sleep 1; done')
    docker('run', '--rm', '--network', 'host', '-v', cert_volume + ':/certs:ro',
           HELPER_IMAGE, 'sh', '-c', check, 'registry-ready', endpoint)
    return endpoint + '/rokorag-dev', {'endpoint': endpoint, 'certificate': certificate}
