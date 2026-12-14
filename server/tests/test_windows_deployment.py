"""Regression coverage for the Windows deployment adapter.

These tests use temporary files to check image selection and file-provider
ingress rendering. They run without a WSL session or Native identity.
"""
import io
import hashlib
import gzip
import json
import tarfile
import base64
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.deployment import docker_operations as ops
from scripts.deployment.installation_paths import installation_base
from scripts.deployment.windows_images import estimate_archive, write_archive
from scripts.deployment.windows_ingress import configure, generate_revision, import_revision, prepare
from shared.public_urls import settings_for
from scripts.deployment.ingress_render import dynamic
from scripts.deployment.windows_plan import enroll, gateway_endpoint, resolve
from scripts.deployment.windows_monitoring import configure_monitoring


@pytest.mark.skipif(os.name != 'nt', reason='The Setup review dialog requires Windows')
def test_upgrade_review_accepts_postgres_shared_memory(tmp_path):
    """GIVEN a 2364 MiB budget WHEN Setup reviews the rendered plan THEN Apply succeeds and the launcher receives 211m of shm."""
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / 'deployment/swarm/development.json').read_text())
    config.update(insecure_local_development=False, observability=False, images={}, secrets={},
                  _backup_staging_ready=False, wsl_containers={'postgres_memory_mib': 2364},
                  ingress=dict(version=1, mode='generated', hostname='eval.example.test', revision='a' * 32))
    config['settings'].update(DOCLING_GPU_UUID='', FASTEMBED_GPU_UUID='', MCP_ENABLED='true',
                              MCP_CLAUDE_ENABLED='true', MCP_OPENAI_ENABLED='false',
                              MCP_IDENTITY_MODE='native_single_user', TRAEFIK_DASHBOARD_ENABLED='false')
    with installation_base(tmp_path):
        stack, _ = resolve(config, None, tmp_path)
        configure(config, stack)
    plan = tmp_path / 'plan.json'
    plan.write_text(json.dumps(stack), encoding='utf-8')
    subprocess.run(['dotnet', 'run', '--project', str(root / 'tests/windows-readiness'),
                    '--', '--setup-pages', str(plan)], check=True, timeout=180)


def test_windows_cloudflare_certificate(tmp_path):
    """GIVEN a fresh WSLC ACME profile WHEN prepared THEN TLS, renewal state and scoped DNS access are ready."""
    from shared.ingress import validate
    source = Path(__file__).resolve().parents[1]
    config = json.loads((source / 'deployment/swarm/development.json').read_text())
    revision = 'a' * 32
    hostname = 'console.example.org'
    config.update(insecure_local_development=False, images={}, secrets={}, _backup_staging_ready=False,
                  ingress=validate(dict(version=1, hostname=hostname,
                  mode='acme', challenge='cloudflare', email='admin@example.org', revision=revision)))
    config['settings'] = settings_for(config)
    state = tmp_path / config['stack']
    with installation_base(tmp_path):
        with pytest.raises(ValueError, match='Cloudflare DNS token is missing'):
            prepare(config, state, source)
        dns = state / 'ingress/dns' / revision
        dns.mkdir(parents=True)
        (dns / 'token').write_text('fixture-zone-credential')
        prepare(config, state, source)
        stack, _, _ = ops.render(config, defer_native_credentials=True)
        routes = configure(config, stack)['http']['routers']
        assert routes['console-ui']['tls']['certResolver'] == routes['identity']['tls']['certResolver'] == 'rokorag'
        mounts = {m['target']: m for m in stack['services']['traefik']['volumes']}
        assert mounts['/var/lib/traefik']['type'] == 'volume'
        assert stack['volumes'][mounts['/var/lib/traefik']['source']]['name'].endswith(revision)
        assert Path(mounts['/run/rokorag-dns']['source']) == dns and mounts['/run/rokorag-dns']['read_only']
        assert '/etc/traefik/certificates' not in mounts
        assert all(p['published'] != 80 for p in stack['services']['traefik']['ports'])
        assert 'fixture-zone-credential' not in json.dumps(stack)
        assert b'BEGIN CERTIFICATE' in (state / 'ingress/trust/bundle.pem').read_bytes()
        for invalid in ('127.0.0.1', 'singlehost'):
            with pytest.raises(ValueError, match='fully qualified'):
                validate(dict(config['ingress'], hostname=invalid))


def test_windows_monitoring_routes_and_collection(tmp_path):
    """GIVEN monitoring enabled WHEN rendering Windows THEN indexing logs and protected HTTPS use private services."""
    import yaml
    config = json.loads((Path(__file__).resolve().parents[1] / 'deployment/swarm/development.json').read_text())
    config.update(insecure_local_development=False, observability=True, images={}, secrets={},
                  _backup_staging_ready=False,
                  ingress=dict(version=1, mode='generated', hostname='eval.example.test', revision='a' * 32))
    config['settings'] = settings_for(config)
    media = tmp_path / 'deployment/signoz'
    media.mkdir(parents=True)
    (media / 'histogram-quantile.tar.gz').write_bytes(b'fixture')
    with installation_base(tmp_path):
        stack, _, assets = ops.render(config, defer_native_credentials=True)
        configure_monitoring(stack, assets, tmp_path, config['stack'])
        routes = configure(config, stack)['http']
    collector = stack['services']['otel-collector']
    cfg = next(c for c in collector['configs'] if c['target'] == '/etc/otel-collector-config.yaml')
    pipeline = yaml.safe_load(assets[cfg['source']])
    assert 'filelog/wsl' in pipeline['service']['pipelines']['logs']['receivers']
    assert stack['services']['indexing-worker']['labels']['rokorag.telemetry'] == 'true'
    assert not collector.get('ports') and not stack['services']['clickhouse'].get('ports')
    assert any('signoz' in name for name in routes['routers']['signoz-ui']['middlewares'])

    # Opt-in runtime check uses an isolated container in a developer WSLC session.
    # The debug exporter isolates log decoding from ClickHouse availability.
    if session := os.environ.get('ROKORAG_TEST_COLLECTOR_SESSION'):
        pipeline['exporters'] = {'debug': {'verbosity': 'detailed'}}
        pipeline['service']['pipelines'] = {'logs': dict(pipeline['service']['pipelines']['logs'], exporters=['debug'])}
        pipeline.pop('connectors')
        encoded = base64.b64encode(yaml.safe_dump(pipeline).encode()).decode()
        # A complete fingerprint block lets filelog identify the test file immediately.
        record = json.dumps(dict(log='qualification-marker-' + 'x' * 1024, stream='stdout',
                                 time='2026-12-01T12:00:00.000000001Z'))
        script = ('set -eu; mkdir -p /var/log/rokorag /var/lib/otel-offsets; '
                  'echo "$1" | base64 -d >/tmp/config; echo "$2" >/var/log/rokorag/test-indexing-worker.log; '
                  'timeout 15 /signoz-otel-collector --config=/tmp/config')
        result = subprocess.run(['wslc', '--session', session, 'system', 'session', 'run', 'docker', 'run',
                                 '--rm', '--network', 'none', '--user', collector['user'], '--entrypoint', '/bin/sh',
                                 collector['image'], '-c', script, 'probe', encoded, record], capture_output=True, text=True)
        output = result.stdout + result.stderr
        assert 'qualification-marker-' in output and 'test-indexing-worker' in output, output


def test_installer_pairing_retries_require_fresh_authorization(tmp_path):
    """GIVEN a pairing code from Setup, WHEN Native asks again, THEN it cannot retry that rejected code."""
    with patch('scripts.deployment.windows_plan.ensure_controller') as controller:
        enroll({}, tmp_path, tmp_path, {'pairing_code': 'rokorag-pair:v3:one-use-test'})
    options = controller.call_args.kwargs
    assert options['refresh_authorization']
    assert options['prompt']('Pairing code') == 'rokorag-pair:v3:one-use-test'
    with pytest.raises(ValueError, match='Return to Windows Setup'):
        options['prompt']('Authorization rejected')


@pytest.mark.parametrize('address', ['eval.example.test', '127.0.0.1'])
def test_installer_certificate_can_be_prepared_before_native_pairing(tmp_path, address):
    """GIVEN an evaluation address, WHEN Setup prepares HTTPS twice, THEN the same certificate covers that address."""
    from cryptography import x509

    src = tmp_path / 'release'
    config_dir = src / 'deployment/traefik'
    config_dir.mkdir(parents=True)
    (config_dir / 'dynamic.yml').write_text('http: {}', encoding='utf-8')
    state = tmp_path / 'installation'
    revision = 'a' * 32
    config = {'ingress': {'version': 1, 'mode': 'generated', 'hostname': address, 'revision': revision}}
    prepare(config, state, src)
    cert_file = state / 'ingress/certificates' / revision / 'chain.pem'
    previous = cert_file.read_bytes()
    leaf, _ = x509.load_pem_x509_certificates(previous)
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert [str(name.value) for name in san] == [address]
    prepare(config, state, src)
    assert cert_file.read_bytes() == previous

    replacement = 'b' * 32
    candidate = dict(config['ingress'], revision=replacement)
    staged = cert_file.parent.parent / replacement
    trust = state / 'ingress/trust/bundle.pem'
    previous_trust = trust.read_bytes()
    generate_revision(candidate, staged)
    assert cert_file.read_bytes() == previous
    assert trust.read_bytes() == previous_trust
    assert (staged / 'chain.pem').read_bytes() != previous


@pytest.mark.parametrize('pfx', [False, True], ids=['pem', 'pfx'])
def test_advanced_https_validates_before_publishing(tmp_path, pfx):
    """GIVEN a private CA and a local certificate, WHEN Setup previews then imports it,
    THEN only the matching address can publish a revision and preview leaves no files behind.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.serialization import pkcs12

    from scripts.deployment.ingress_certificates import generate_certificate

    address = 'installer.example.test'
    leaf, key, ca, _ = generate_certificate(address, 30)
    trust = tmp_path / 'trust.pem'
    trust.write_bytes(ca)
    request = {'trust': str(trust), 'pfx': pfx}
    if pfx:
        password = b'pfx-test-password'
        certificate = tmp_path / 'certificate.pfx'
        certificate.write_bytes(pkcs12.serialize_key_and_certificates(
            b'RokoRAG', serialization.load_pem_private_key(key, None),
            x509.load_pem_x509_certificate(leaf), [x509.load_pem_x509_certificate(ca)],
            serialization.BestAvailableEncryption(password),
        ))
        request['password'] = password.decode()
    else:
        certificate = tmp_path / 'chain.pem'
        certificate.write_bytes(leaf + ca)
        key_file = tmp_path / 'key.pem'
        key_file.write_bytes(key)
        request['key'] = str(key_file)
    request['certificate'] = str(certificate)
    before = set(tmp_path.iterdir())
    preview = import_revision(address, request)
    assert set(tmp_path.iterdir()) == before
    assert 'PRIVATE KEY' not in json.dumps(preview)
    assert 'pfx-test-password' not in json.dumps(preview)

    revision = tmp_path / 'state/ingress/certificates' / ('a' * 32)
    with pytest.raises(ValueError, match='address|hostname|match|cover'):
        import_revision('other.example.test', request, revision)
    assert not revision.parent.exists()
    trust.write_bytes(leaf)
    with pytest.raises(ValueError, match='PEM CA certificates'):
        import_revision(address, request, revision)
    assert not revision.parent.exists()
    trust.write_bytes(ca)
    assert import_revision(address, request, revision) == preview
    assert (revision / 'ca.pem').read_bytes() == ca
    assert x509.load_pem_x509_certificate((revision / 'chain.pem').read_bytes()) == x509.load_pem_x509_certificate(leaf)
    assert serialization.load_pem_private_key((revision / 'key.pem').read_bytes(), None).public_key().public_numbers() == (
        serialization.load_pem_private_key(key, None).public_key().public_numbers()
    )


def test_import_includes_only_selected_tags_and_their_layers(tmp_path):
    """GIVEN a mixed CPU/GPU bundle WHEN CPU is selected THEN GPU-only layers stay on the host."""
    source = tmp_path / 'images.tar'
    output = tmp_path / 'cpu.tar'
    entries = [dict(RepoTags=[variant + ':1'], Config=variant, Layers=['shared', variant + '-layer'])
               for variant in ('cpu', 'gpu')]
    entries[0]['RepoTags'] = ['docker.io/rokorag-build/cpu:1']
    with tarfile.open(source, 'w') as bundle:
        for name in ('cpu', 'gpu', 'shared', 'cpu-layer', 'gpu-layer', 'manifest.json'):
            content = json.dumps(entries).encode() if name == 'manifest.json' else name.encode()
            header = tarfile.TarInfo(name)
            header.size = len(content)
            bundle.addfile(header, io.BytesIO(content))
    write_archive(source, output, ['rokorag-build/cpu:1'])
    with tarfile.open(output) as filtered:
        assert set(filtered.getnames()) == {'cpu', 'cpu-layer', 'shared', 'manifest.json'}
        assert json.load(filtered.extractfile('manifest.json')) == [dict(entries[0], RepoTags=['rokorag-build/cpu:1'])]
        assert filtered.extractfile('cpu-layer').read() == b'cpu-layer'


def test_upgrade_space_matches_filtered_archive_and_existing_layers(tmp_path):
    """GIVEN shared, cached and compressed layers WHEN estimating THEN count only the additional disk use."""
    source, output = tmp_path / 'release.tar', tmp_path / 'filtered.tar'
    refs = ['app:1', 'worker:1']
    shared, new = b'already installed', b'new content' * 2048
    members = {'shared': shared, 'new': gzip.compress(new)}
    entries = []
    for tag in refs:
        config = json.dumps({'tag': tag, 'rootfs': {'diff_ids': ['shared', 'new']}}).encode()
        members[tag] = config
        entries.append(dict(RepoTags=[tag], Config=tag, Layers=['shared', 'new']))
    members['manifest.json'] = json.dumps(entries).encode()
    with tarfile.open(source, 'w') as archive:
        for name, data in members.items():
            header = tarfile.TarInfo(name)
            header.size = len(data)
            archive.addfile(header, io.BytesIO(data))
    ids = {tag: 'sha256:' + hashlib.sha256(members[tag]).hexdigest() for tag in refs}
    for cached in [{}, {refs[0]: ids[refs[0]]}, ids]:
        missing = sorted(set(refs) - cached.keys())
        info = estimate_archive(source, refs, cached, ['shared'])
        if missing:
            write_archive(source, output, missing)
        assert info == dict(verified=cached, temporary=output.stat().st_size if missing else 0,
                            growth=len(new) if missing else 0)


def test_https_routes_use_internal_aliases_and_preserve_authentication():
    """GIVEN a routed service WHEN adapting Swarm labels THEN HTTPS keeps its upstream and auth middleware."""
    edge = dict(deploy=dict(labels={}), command=['--providers.swarm=true', '--providers.file.watch=true'],
                volumes=[dict(target='/var/run/docker.sock')], networks=['rokorag'])
    labels = {'traefik.http.routers.ui.entrypoints': 'websecure',
              'traefik.http.routers.ui.rule': 'Host(`app.example.test`)',
              'traefik.http.routers.ui.middlewares': 'auth@swarm',
              'traefik.http.routers.ui.tls': 'true',
              'traefik.http.services.ui.loadbalancer.server.port': '8010'}
    edge['ports'] = [dict(published=9443)]
    stack = dict(services={'traefik': edge, 'console': dict(deploy=dict(labels=labels))})
    for internal in ('postgres', 'fastembed', 'docling'):
        stack['services'][internal] = dict(deploy=dict(labels={}), ports=[dict(published=5001)])
    profile = dict(version=1, mode='generated', hostname='app.example.test', revision='a' * 32)
    http = configure(dict(ingress=profile), stack)['http']
    assert http['routers']['ui']['middlewares'] == ['auth@file']
    assert http['routers']['ui']['entryPoints'] == ['websecure']
    assert http['services']['ui']['loadBalancer']['servers'] == [dict(url='http://console:8010')]
    assert edge['networks'] == {'rokorag': {'aliases': ['app.example.test']}}
    assert edge['volumes'] == []
    assert edge['command'] == ['--providers.file.watch=true']
    assert {name: spec['ports'] for name, spec in stack['services'].items() if 'ports' in spec} == {
        'traefik': [dict(published=9443)],
    }


def test_custom_https_port_is_used_for_identity_origin():
    """GIVEN a Windows HTTPS port WHEN resolving identity THEN URLs and proxy headers use it."""
    profile = dict(version=1, mode='generated', hostname='192.0.2.10', revision='a' * 32)
    assert settings_for(dict(ingress=profile, settings={}))['CONSOLE_PUBLIC_URL'] == 'https://192.0.2.10'
    profile['port'] = 9443
    settings = settings_for(dict(ingress=profile, settings={}))
    assert settings['CONSOLE_PUBLIC_URL'] == 'https://192.0.2.10:9443'
    assert settings['KEYCLOAK_PUBLIC_URL'] == 'https://192.0.2.10:9443/identity'
    assert settings['OAUTH2_PROXY_WHITELIST_DOMAINS'] == '192.0.2.10:9443'
    headers = json.loads(dynamic(profile))['http']['middlewares']['identity-origin']['headers']['customRequestHeaders']
    assert headers['X-Forwarded-Host'] == '192.0.2.10:9443'
    assert headers['X-Forwarded-Port'] == '9443'


def test_same_host_native_endpoint_uses_wsl_loopback():
    """GIVEN local and remote Native addresses WHEN rendering the gateway THEN only local traffic uses host loopback."""
    local = ['192.0.2.10']
    assert gateway_endpoint('https://192.0.2.10:7446', local) == 'https://host.wslc.internal:7446'
    assert gateway_endpoint('https://192.0.2.11:7446', local) == 'https://192.0.2.11:7446'


def test_claude_local_and_cloudflare_routes_preserve_the_native_boundary(tmp_path):
    """GIVEN Personal Claude settings WHEN planning Windows THEN local OAuth and MCP reach the private direct service."""
    source = Path(__file__).resolve().parents[1] / 'deployment/swarm/development.json'
    config = json.loads(source.read_text(encoding='utf-8'))
    config.update(insecure_local_development=False, observability=False, images={}, secrets={},
                  _backup_staging_ready=False,
                  ingress=dict(version=1, mode='generated', hostname='app.example.test', revision='a' * 32))
    config['settings'].update(MCP_ENABLED='true', MCP_CLAUDE_ENABLED='true', MCP_OPENAI_ENABLED='false',
                              MCP_IDENTITY_MODE='native_single_user', DOCLING_GPU_UUID='', FASTEMBED_GPU_UUID='')
    with installation_base(tmp_path):
        stack, _ = resolve(config, None, tmp_path)
        routes = configure(config, stack)
    services = stack['services']
    assert services['rokorag']['environment']['MCP_IDENTITY_MODE'] == config['settings']['MCP_IDENTITY_MODE']
    assert {name for name in services if name.startswith('mcp')} == {'mcp-claude', 'mcp-direct', 'mcp-tunnel-manager'}
    assert services['console']['environment']['MCP_ENABLED'] == 'true'
    assert services['mcp-claude']['networks'] == ['rokorag']
    assert set(services['mcp-tunnel-manager']['networks']) == {'rokorag', 'native-access'}
    assert all(not services[name].get('ports') for name in ('mcp-claude', 'mcp-direct', 'mcp-tunnel-manager'))
    assert services['mcp-direct']['networks'] == ['rokorag']
    router = routes['http']['routers']['mcp-direct']
    assert 'Path(`/oauth/register`)' in router['rule'] and 'Path(`/mcp`)' in router['rule']
    assert routes['http']['services'][router['service']]['loadBalancer']['servers'] == [{'url': 'http://mcp-direct:8025'}]
    runtime = next(mount for mount in services['mcp-claude']['volumes'] if mount['target'] == '/run/rokorag-chat')
    assert runtime['read_only'] is True
