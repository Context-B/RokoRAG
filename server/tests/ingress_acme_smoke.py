"""Opt-in HTTP-01 integration against Let's Encrypt's local Pebble test CA.

No public DNS, public ports, or customer credentials are used. Production settings
cannot select this test CA. Run: python -m tests.ingress_acme_smoke
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import uuid


def main():
    env = dict(os.environ, MSYS_NO_PATHCONV='1')
    def docker(*args):
        return subprocess.check_output(['docker', *args], text=True, env=env, stderr=subprocess.STDOUT).strip()
    prefix = 'rokorag-acme-test-' + uuid.uuid4().hex[:8]
    ca, edge, network = prefix + '-ca', prefix + '-edge', prefix + '-net'
    image = json.loads(Path('deployment/swarm/stack.template.json').read_text())['services']['traefik']['image']
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        try:
            docker('network', 'create', network)
            docker('create', '--name', ca, '--network', network, '--network-alias', 'pebble',
                   '-e', 'PEBBLE_VA_NOSLEEP=1', '-e', 'PEBBLE_WFE_NONCEREJECT=0',
                   'ghcr.io/letsencrypt/pebble:latest', '-config', '/config.json')
            docker('cp', ca + ':/test/config/pebble-config.json', str(root / 'ca.json'))
            config = json.loads((root / 'ca.json').read_text())
            config['pebble']['httpPort'] = 80
            # Force the certificate into Traefik's renewal window so restart
            # exercises renewal without waiting weeks or changing system time.
            config['pebble']['profiles']['default']['validityPeriod'] = 60
            (root / 'ca.json').write_text(json.dumps(config))
            docker('cp', str(root / 'ca.json'), ca + ':/config.json')
            docker('cp', ca + ':/test/certs/pebble.minica.pem', str(root / 'ca.pem'))
            docker('start', ca)
            (root / 'request.yml').write_text(json.dumps({'http': {'routers': {'probe': {
                'rule': 'Host(`rokorag.example.com`)', 'entryPoints': ['probe'], 'service': 'noop@internal',
                'tls': {'certResolver': 'rokorag'}}}}}))
            docker('create', '--name', edge, '--network', network, '--network-alias', 'rokorag.example.com', image,
                   '--providers.file.filename=/request.yml', '--entrypoints.probe.address=:8443',
                   '--entrypoints.acme.address=:80', '--certificatesresolvers.rokorag.acme.email=test@example.com',
                   '--certificatesresolvers.rokorag.acme.storage=/acme.json',
                   '--certificatesresolvers.rokorag.acme.httpchallenge.entrypoint=acme',
                   '--certificatesresolvers.rokorag.acme.caserver=https://pebble:14000/dir',
                   '--certificatesresolvers.rokorag.acme.caservername=localhost',
                   '--certificatesresolvers.rokorag.acme.cacertificates=/ca.pem')
            docker('cp', str(root / 'ca.pem'), edge + ':/ca.pem')
            docker('cp', str(root / 'request.yml'), edge + ':/request.yml')
            docker('start', edge)
            deadline = time.monotonic() + 60
            state = {}
            while time.monotonic() < deadline:
                try:
                    docker('cp', edge + ':/acme.json', str(root / 'acme.json'))
                    state = json.loads((root / 'acme.json').read_text())
                    if state.get('rokorag', {}).get('Certificates'):
                        break
                except (subprocess.CalledProcessError, ValueError):
                    pass
                time.sleep(2)
            assert state.get('rokorag', {}).get('Certificates'), 'HTTP-01 issuance failed'
            certificate = state['rokorag']['Certificates'][0]['certificate']
            account = state['rokorag']['Account']
            docker('restart', edge)
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                docker('cp', edge + ':/acme.json', str(root / 'after.json'))
                after = json.loads((root / 'after.json').read_text())
                if after['rokorag']['Certificates'][0]['certificate'] != certificate:
                    break
                time.sleep(2)
            assert after['rokorag']['Account'] == account
            assert after['rokorag']['Certificates'][0]['certificate'] != certificate, 'Near-expiry certificate was not renewed'
            print('PASS: real ACME HTTP-01 issuance, automatic renewal, and persisted account reuse against Pebble.')
        except Exception:
            for name in (ca, edge):
                try:
                    print(docker('logs', name))
                except subprocess.CalledProcessError:
                    pass
            raise
        finally:
            for name in (edge, ca):
                subprocess.run(['docker', 'rm', '-f', name], env=env, capture_output=True)
            subprocess.run(['docker', 'network', 'rm', network], env=env, capture_output=True)


if __name__ == '__main__':
    main()
