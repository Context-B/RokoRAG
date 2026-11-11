"""Opt-in isolated Traefik TLS/base-path/hot-reload check; no Swarm changes.

Run: python -m tests.ingress_runtime_smoke
Uses an existing pinned Traefik image, random loopback ports, and removes its container.
"""
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import time
import uuid
from tests.test_ingress import certificates, profile
from scripts.deployment.ingress_render import dynamic


def main():
    name = 'rokorag-https-test-' + uuid.uuid4().hex[:10]
    image = json.loads(Path('deployment/swarm/stack.template.json').read_text())['services']['traefik']['image']
    env = dict(os.environ, MSYS_NO_PATHCONV='1')
    def docker(*args):
        return subprocess.check_output(['docker', *args], text=True, env=env, stderr=subprocess.STDOUT).strip()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        config = root / 'config'
        config.mkdir(parents=True)
        certs = root / 'traefik' / 'certificates'
        def prepare(revision):
            _, _, _, chain, key, ca = certificates()
            path = certs / revision
            path.mkdir(parents=True)
            (path / 'chain.pem').write_bytes(chain)
            (path / 'key.pem').write_bytes(key)
            (config / 'tls.yml').write_text(dynamic(dict(profile(), revision=revision)))
            return ssl.create_default_context(cadata=ca.decode())
        context = prepare('a' * 32)
        routes = {'http': {'routers': {'gateway': {'rule': 'Host(`rokorag.example.com`) && PathPrefix(`/gateway/`)',
                  'entryPoints': ['websecure'], 'service': 'api@internal', 'tls': {'options': 'rokorag@file'}}}}}
        (config / 'routes.yml').write_text(json.dumps(routes))
        try:
            docker('create', '--name', name, '-p', '127.0.0.1::8443', '-p', '127.0.0.1::8080', image,
                   '--entrypoints.websecure.address=:8443', '--entrypoints.acme.address=:8080',
                   '--providers.file.directory=/config', '--providers.file.watch=true',
                   '--api.dashboard=true', '--api.basepath=/gateway')
            docker('cp', str(config), name + ':/config')
            docker('cp', str(certs.parent), name + ':/etc/traefik')
            docker('start', name)
            inspection = json.loads(docker('inspect', name))[0]
            ports = inspection['NetworkSettings']['Ports']
            port = int(ports['8443/tcp'][0]['HostPort'])
            http_port = int(ports['8080/tcp'][0]['HostPort'])
            def request(path, tls=True, hostname='rokorag.example.com', ctx=context):
                raw = socket.create_connection(('127.0.0.1', port if tls else http_port), timeout=3)
                connection = ctx.wrap_socket(raw, server_hostname=hostname) if tls else raw
                with connection:
                    connection.sendall(f'GET {path} HTTP/1.1\r\nHost: {hostname}\r\nConnection: close\r\n\r\n'.encode())
                    return connection.recv(4096).split(b'\r\n')[0]
            def wait(ctx):
                deadline = time.monotonic() + 30
                while True:
                    try:
                        assert b' 200 ' in request('/gateway/api/version', ctx=ctx)
                        return
                    except (OSError, AssertionError):
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(1)
            wait(context)
            assert b' 200 ' in request('/gateway/dashboard/')
            assert b' 404 ' in request('/', tls=False)
            assert b' 404 ' in request('/gateway/api/version', tls=False)
            try:
                # Disable client verification only for this negative assertion:
                # rejection must come from Traefik's SNI policy, not our client.
                request('/gateway/dashboard/', hostname='unknown.example.com', ctx=ssl._create_unverified_context())
                raise AssertionError('Unknown SNI was accepted')
            except ssl.SSLError:
                pass
            replacement = prepare('b' * 32)
            docker('cp', str(certs / ('b' * 32)), name + ':/etc/traefik/certificates/' + ('b' * 32))
            docker('cp', str(config / 'tls.yml'), name + ':/config/replacement.tmp')
            docker('exec', name, 'mv', '/config/replacement.tmp', '/config/tls.yml')
            wait(replacement)
            from scripts.deployment.ingress_certificates import generate_certificate
            chain, key, ca, _ = generate_certificate('127.0.0.1', 30)
            ip_profile = dict(profile(), mode='generated', hostname='127.0.0.1', revision='c' * 32, validity_days=30)
            path = certs / ip_profile['revision']
            path.mkdir()
            (path / 'chain.pem').write_bytes(chain)
            (path / 'key.pem').write_bytes(key)
            docker('cp', str(path), name + ':/etc/traefik/certificates/' + ip_profile['revision'])
            (config / 'tls.yml').write_text(dynamic(ip_profile))
            routes['http']['routers']['gateway']['rule'] = 'Host(`127.0.0.1`) && PathPrefix(`/gateway/`)'
            routes['http']['routers']['gateway']['tls']['options'] = 'default'
            (config / 'routes.yml').write_text(json.dumps(routes))
            for filename in ('routes.yml', 'tls.yml'):
                docker('cp', str(config / filename), name + ':/config/replacement.tmp')
                docker('exec', name, 'mv', '/config/replacement.tmp', '/config/' + filename)
            ip_context = ssl.create_default_context(cadata=ca.decode())
            deadline = time.monotonic() + 30
            while True:
                try:
                    assert b' 200 ' in request('/gateway/api/version', hostname='127.0.0.1', ctx=ip_context)
                    break
                except (OSError, AssertionError):
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(1)
            print('PASS: trusted DNS and generated IP TLS, gateway paths, HTTP isolation, unknown SNI rejection, and certificate hot reload.')
        except Exception:
            print(docker('logs', name))
            raise
        finally:
            subprocess.run(['docker', 'rm', '-f', name], env=env, capture_output=True)


if __name__ == '__main__':
    main()
