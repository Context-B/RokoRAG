"""Install a development bundle's public certificate in its Linux Docker engine."""
import hashlib
import re
from pathlib import Path

HELPER_IMAGE = 'alpine:3.23'


def install_trust(docker, endpoint, certificate):
    certificate = certificate.replace('\r\n', '\n')
    if not re.fullmatch(r'[a-z0-9][a-z0-9.-]*:[0-9]{1,5}', endpoint):
        raise ValueError('Invalid development registry endpoint.')
    if '-----BEGIN CERTIFICATE-----' not in certificate:
        raise ValueError('Invalid development registry certificate.')
    # The mount is on the daemon host, including when Docker is accessed over WSL/SSH.
    # Never replace an existing, different trust anchor for the same endpoint.
    script = ('set -eu; d=/trust/$1; mkdir -p "$d"; t=$(mktemp "$d/.ca.XXXXXX"); '
              'trap \'rm -f "$t"\' EXIT; tr -d \'\\r\' > "$t"; '
              'if [ -f "$d/ca.crt" ]; then tr -d \'\\r\' < "$d/ca.crt" | cmp -s "$t" - || '
              '{ echo "Registry certificate differs from installed trust" >&2; exit 1; }; '
              'else chmod 644 "$t"; mv "$t" "$d/ca.crt"; fi')
    docker.run('run', '--rm', '-i', '-v', '/etc/docker/certs.d:/trust', HELPER_IMAGE,
               'sh', '-c', script, 'trust-registry', endpoint, input=certificate)


def trust_bundle_registry(root, docker, manifest):
    registry = manifest.get('developmentRegistry')
    if not registry:
        return
    relative = registry['certificate']
    path = (Path(root) / relative).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError('Invalid development registry certificate path.')
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest.get('files', {}).get(relative):
        raise ValueError('Development registry certificate checksum mismatch.')
    print(f"Configuring Docker trust for development registry {registry['endpoint']}", flush=True)
    install_trust(docker, registry['endpoint'], data.decode('ascii'))
