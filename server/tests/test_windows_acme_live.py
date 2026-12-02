"""Qualify DNS-01 certificate delivery in a disposable WSLC network.

Set ROKORAG_TEST_ACME_SESSION to run the pytest entry point. It creates temporary
containers, a volume and a local Pebble CA, drives real DNS TXT validation, and
checks certificates on a published TLS socket. The accelerated lab substitutes
a local DNS writer for the Cloudflare API. A separate opt-in staging test uses
the explicitly supplied public hostname and Cloudflare credential.
"""
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import time
import uuid

import pytest


def test_live_dns_renewal(tmp_path):
    """GIVEN a short-lived DNS certificate WHEN Traefik renews THEN Windows receives the new leaf without a restart."""
    session = os.getenv('ROKORAG_TEST_ACME_SESSION')
    if not session:
        pytest.skip('Select a WSLC session to run the isolated DNS-01 lab.')

    def wsl(*args):
        """Invoke WSLC in the selected session and return captured output for this disposable fixture."""
        return subprocess.check_output(['wslc', '--session', session, *args], text=True).strip()

    prefix = 'acme-test-' + uuid.uuid4().hex[:12]
    net, ca, dns, edge, volume = [prefix + '-' + suffix for suffix in ('net', 'ca', 'dns', 'edge', 'state')]
    image = json.loads((Path(__file__).resolve().parents[1] /
                       'deployment/swarm/stack.template.json').read_text())['services']['traefik']['image']
    hostname = 'console.example.org'
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    pebble = 'ghcr.io/letsencrypt/pebble@sha256:0c81f05db371f436c97fb894bd6d2ab8fc9c8e2ce40f8bef8a8e15941bcd75ef'
    challenge = 'ghcr.io/letsencrypt/pebble-challtestsrv@sha256:0152c8cb506e2ecba2900ed47d23932e27e3e6575a7d2c8ef93c7719ee3dea4c'
    wsl('network', 'create', net)
    try:
        wsl('volume', 'create', volume)
        wsl('run', '-d', '--name', dns, '--network', net, '--network-alias', 'dns', challenge)
        ip = json.loads(wsl('inspect', dns))[0]['NetworkSettings']['Networks'][net]['IPAddress']
        wsl('create', '--name', ca, '--network', net, '--network-alias', 'pebble',
            '-e', 'PEBBLE_VA_NOSLEEP=1', '-e', 'PEBBLE_WFE_NONCEREJECT=0',
            '-v', f'{tmp_path}:/lab:ro', pebble, '-config', '/lab/pebble.json', '-dnsserver', ip + ':8053')
        config = tmp_path / 'pebble.json'
        wsl('cp', ca + ':/test/config/pebble-config.json', str(config))
        settings = json.loads(config.read_text())
        # Ten-minute leaves are valid during the test but inside the lab resolver's renewal window.
        for profile in settings['pebble']['profiles'].values():
            profile['validityPeriod'] = 600
        config.write_text(json.dumps(settings))
        wsl('cp', ca + ':/test/certs/pebble.minica.pem', str(tmp_path / 'ca.pem'))
        wsl('start', ca)
        (tmp_path / 'route.yml').write_text(json.dumps({'http': {'routers': {'probe': {
            'rule': f'Host(`{hostname}`)', 'entryPoints': ['probe'], 'service': 'noop@internal',
            'tls': {'certResolver': 'rokorag'}}}}}))
        # The exec provider receives the challenge FQDN and computed TXT value as separate arguments.
        (tmp_path / 'provider').write_text(
            '#!/bin/sh\nset -eu\ncase "$1" in present) action=set-txt;; cleanup) action=clear-txt;; *) exit 1;; esac\n'
            'body=$(printf \'{"host":"%s","value":"%s"}\' "$2" "$3")\n'
            'wget -qO /dev/null --post-data="$body" "http://dns:8055/$action"\n'
            'echo "$action" >> /var/lib/traefik/test-actions\n', newline='\n')
        edge_args = ['run', '-d', '--name', edge, '--network', net, '-p', f'127.0.0.1:{port}:8443',
            '-v', f'{tmp_path}:/lab:ro', '-v', f'{volume}:/var/lib/traefik',
            '-e', 'EXEC_PATH=/tmp/provider', '--entrypoint', 'sh', image, '-ec',
            'cp /lab/provider /tmp/provider; chmod 700 /tmp/provider; exec traefik "$@"', 'lab',
            '--entrypoints.probe.address=:8443', '--providers.file.filename=/lab/route.yml',
            '--certificatesresolvers.rokorag.acme.storage=/var/lib/traefik/acme.json',
            '--certificatesresolvers.rokorag.acme.email=lab@example.org',
            '--certificatesresolvers.rokorag.acme.caserver=https://pebble:14000/dir',
            '--certificatesresolvers.rokorag.acme.caservername=localhost',
            '--certificatesresolvers.rokorag.acme.cacertificates=/lab/ca.pem',
            '--certificatesresolvers.rokorag.acme.certificatesduration=1',
            '--certificatesresolvers.rokorag.acme.dnschallenge.provider=exec',
            '--certificatesresolvers.rokorag.acme.dnschallenge.resolvers=' + ip + ':8053',
            '--certificatesresolvers.rokorag.acme.dnschallenge.propagation.disableanschecks=true',
            '--certificatesresolvers.rokorag.acme.dnschallenge.propagation.requireallrns=true']
        wsl(*edge_args)
        roots = wsl('exec', edge, 'wget', '-qO-', '--no-check-certificate', 'https://pebble:15000/roots/0')
        context = ssl.create_default_context(cadata=roots)

        def served(previous=None):
            """Return a trusted leaf distinct from the previous one, allowing two one-minute renewal ticks."""
            deadline = time.monotonic() + 135
            while time.monotonic() < deadline:
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=2) as raw:
                        with context.wrap_socket(raw, server_hostname=hostname) as tls:
                            leaf = tls.getpeercert(binary_form=True)
                            if leaf != previous:
                                return leaf
                except OSError:
                    pass
                time.sleep(1)
            raise AssertionError('No matching issued certificate arrived on the Windows HTTPS listener')

        first = served()
        renewed = served(first)
        actions = wsl('exec', edge, 'cat', '/var/lib/traefik/test-actions').splitlines()
        assert actions.count('set-txt') >= 1 and actions.count('set-txt') == actions.count('clear-txt')
        # A candidate with rejected DNS writes must not replace the active certificate.
        failed = edge + '-failed'
        wsl('volume', 'create', volume + '-failed')
        failure_args = edge_args.copy()
        failure_args[failure_args.index(edge)] = failed
        del failure_args[failure_args.index('-p'):failure_args.index('-p') + 2]
        failure_args[failure_args.index('EXEC_PATH=/tmp/provider')] = 'EXEC_PATH=/bin/false'
        failure_args[failure_args.index(f'{volume}:/var/lib/traefik')] = f'{volume}-failed:/var/lib/traefik'
        wsl(*failure_args)
        # A local DNS writer rejects immediately; allow the CA to process its first order.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            output = subprocess.run(['wslc', '--session', session, 'logs', '--tail', '12', failed],
                                    capture_output=True, text=True, check=True)
            if 'error presenting token' in (output.stdout + output.stderr).lower():
                break
            time.sleep(1)
        else:
            pytest.fail('The candidate did not report its rejected DNS write')
        assert served() == renewed
        wsl('stop', ca)
        digest = wsl('exec', edge, 'sha256sum', '/var/lib/traefik/acme.json')
        wsl('restart', edge)
        assert served() == renewed  # No CA is available to replace a lost certificate after restart.
        wsl('remove', '--force', edge)
        wsl(*edge_args)
        assert served() == renewed
        assert wsl('exec', edge, 'sha256sum', '/var/lib/traefik/acme.json') == digest
    finally:
        for kind, args in [('container', [edge + '-failed', edge, ca, dns]), ('volume', [volume + '-failed', volume]), ('network', [net])]:
            for name in args:
                command = ['remove', '--force'] if kind == 'container' else [kind, 'remove']
                subprocess.run(['wslc', '--session', session, *command, name], capture_output=True)


def test_cloudflare_public_staging(tmp_path):
    """GIVEN an authorized Cloudflare test zone WHEN staging issues THEN the leaf validates and challenge records are cleaned up."""
    import httpx
    from scripts.deployment import docker_operations as ops
    from scripts.deployment.installation_paths import installation_base
    from scripts.deployment.windows_ingress import configure
    from shared.ingress import validate
    from shared.public_urls import settings_for

    session = os.getenv('ROKORAG_TEST_ACME_SESSION')
    hostname = os.getenv('ROKORAG_TEST_ACME_HOSTNAME')
    if not (session and hostname):
        pytest.skip('An authorized Cloudflare staging hostname and WSLC session are required.')
    token_file = Path(os.environ['ROKORAG_TEST_ACME_TOKEN_FILE']).resolve(strict=True)
    email = os.environ['ROKORAG_TEST_ACME_EMAIL']
    zone = os.environ['ROKORAG_TEST_ACME_ZONE_ID']
    context = ssl.create_default_context(cafile=os.environ['ROKORAG_TEST_ACME_STAGING_ROOTS'])
    install = 'acme-stage-' + uuid.uuid4().hex[:12]
    source = Path(__file__).resolve().parents[1]
    config = json.loads((source / 'deployment/swarm/development.json').read_text())
    config.update(stack=install, images={}, secrets={}, insecure_local_development=False,
                  ingress=validate(dict(version=1, hostname=hostname, mode='acme', challenge='cloudflare',
                                        email=email, revision=uuid.uuid4().hex)))
    config['settings'] = settings_for(config)
    with installation_base(tmp_path):
        stack, _, _ = ops.render(config, defer_native_credentials=True)
        routers = configure(config, stack)['http']['routers']
    # Use the deployed Console router's exact host rule and TLS settings on an isolated listener.
    route = dict(routers['console-ui'], entryPoints=['probe'], service='noop@internal')
    route.pop('middlewares', None)
    route['tls'].pop('options', None)
    route_file = tmp_path / 'route.yml'
    route_file.write_text(json.dumps({'http': {'routers': {'console': route}}}))
    edge = stack['services']['traefik']
    flags = [arg for arg in edge['command'] if arg.startswith('--certificatesresolvers.')]
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    cli = ['wslc', '--session', session]
    volume = stack['volumes']['acme_state']['name']
    with httpx.Client(base_url='https://api.cloudflare.com/client/v4/',
                      headers={'Authorization': 'Bearer ' + token_file.read_text().strip()}) as cloudflare:
        def records():
            """Return TXT record IDs at this challenge name so unrelated existing records are preserved."""
            response = cloudflare.get(f'zones/{zone}/dns_records', params={'name': '_acme-challenge.' + hostname, 'type': 'TXT'})
            response.raise_for_status()
            return {item['id'] for item in response.json()['result']}

        previous = records()
        subprocess.run(cli + ['volume', 'create', volume], check=True)
        try:
            subprocess.run(cli + ['run', '-d', '--name', install, '-p', f'127.0.0.1:{port}:8443',
                '-v', f'{route_file}:/lab/route.yml:ro', '-v', f'{token_file}:/run/rokorag-dns/token:ro',
                '-v', f'{volume}:/var/lib/traefik', '-e', 'CF_DNS_API_TOKEN_FILE=/run/rokorag-dns/token',
                edge['image'], '--providers.file.filename=/lab/route.yml', '--entrypoints.probe.address=:8443',
                *flags, '--certificatesresolvers.rokorag.acme.caserver=https://acme-staging-v02.api.letsencrypt.org/directory'], check=True)
            # Match Setup's issuance deadline and verify the served chain against staging-only roots.
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=3) as raw:
                        with context.wrap_socket(raw, server_hostname=hostname):
                            break
                except OSError:
                    time.sleep(2)
            else:
                pytest.fail('No trusted staging certificate reached the Windows listener.')
            assert records() == previous
        finally:
            subprocess.run(cli + ['remove', '--force', install], capture_output=True)
            subprocess.run(cli + ['volume', 'remove', volume], capture_output=True)
