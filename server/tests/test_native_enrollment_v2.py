import base64
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import ssl
import threading
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
import pytest

from shared import native_enrollment as enrollment
from deployment.swarm import native_credentials


@pytest.mark.parametrize('before, after', [(' ', ''), ('', ' '), (' \t\r\n', '\r\n\t '), ('\u00a0', '\u2003')])
def test_pairing_code_trims_surrounding_whitespace(before, after):
    """
    GIVEN native enrollment v2 with the supplied before, after cases.
    WHEN enrollment.decode_code() runs.
    THEN enrollment.decode_code() equals code and enrollment.EnrollmentError is raised.
    """
    instance = str(uuid4())
    code = {'protocol_version': 3, 'instance_id': instance,
            'server_name': f'native-{instance}.rokorag.invalid',
            'endpoint': 'https://native.test:7446', 'authorization_id': str(uuid4()),
            'root_spki_sha256': 'ab' * 32, 'secret': base64.b64encode(b'x' * 32).decode(),
            'expires_at': datetime.now(timezone.utc).isoformat()}
    encoded = 'rokorag-pair:v3:' + base64.b64encode(json.dumps(code).encode()).decode()
    assert enrollment.decode_code(before + encoded + after) == code
    with pytest.raises(enrollment.EnrollmentError, match='Invalid pairing code'):
        enrollment.decode_code(encoded[:30] + ' ' + encoded[30:])


@pytest.mark.parametrize('error, expected', [
    (TimeoutError('sensitive detail'), 'timed out'),
    (ConnectionRefusedError('sensitive detail'), 'Connection refused'),
    (enrollment.socket.gaierror('sensitive detail'), 'Host not found'),
    (OSError(enrollment.errno.EHOSTUNREACH, 'sensitive detail'), 'No route'),
    (ssl.SSLCertVerificationError('sensitive detail'), 'certificate verification failed'),
    (ssl.SSLError('sensitive detail'), 'TLS negotiation failed'),
    (ConnectionResetError('sensitive detail'), 'interrupted'),
])
@pytest.mark.parametrize('bootstrap', [True, False])
def test_transport_errors_are_actionable_and_redacted(monkeypatch, error, expected, bootstrap):
    """
    GIVEN native enrollment v2 with the supplied error, expected, bootstrap cases.
    WHEN pytest.raises() runs.
    THEN transport errors are actionable and redacted.
    """
    from unittest.mock import Mock
    connection = Mock()
    connection.request.side_effect = error
    identity = {'endpoint': 'https://native.example:7446'}
    if bootstrap:
        monkeypatch.setattr(enrollment.http.client, 'HTTPSConnection', lambda *a, **kw: connection)
        action = lambda: enrollment.bootstrap(identity)
    else:
        client = object.__new__(enrollment.Client)
        client.identity = identity
        monkeypatch.setattr(client, 'connection', lambda: connection)
        action = lambda: client.exchange('POST', '/pairing/v3/enroll', {'secret': 'sensitive detail'})
    with pytest.raises(enrollment.EnrollmentError) as caught:
        action()
    message = str(caught.value)
    assert expected in message
    assert 'https://native.example:7446' in message
    assert 'sensitive detail' not in message
    assert not isinstance(caught.value, OSError)
    connection.close.assert_called_once()


@pytest.fixture
def authority(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    now = datetime.now(timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'test root')])
    root = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=5))
            .not_valid_after(now+timedelta(days=365)).add_extension(x509.BasicConstraints(ca=True, path_length=1), True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
            .sign(key, hashes.SHA256()))
    instance = str(uuid4())
    root_pem = root.public_bytes(serialization.Encoding.PEM).decode()
    identity = {'protocol_version': 3, 'instance_id': instance, 'server_name': f'native-{instance}.rokorag.invalid', 'root': root_pem,
        'root_spki_sha256': hashlib.sha256(key.public_key().public_bytes(serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()}
    def issue(csr, controller, role):
        request = x509.load_pem_x509_csr(csr.encode())
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(request.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=5)).not_valid_after(now+timedelta(days=90))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), True)
            .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(
                f'spiffe://rokorag.local/controller/{controller}/role/{role}')]), False).sign(key, hashes.SHA256()))
        return {'controller_id': controller, 'certificate': cert.public_bytes(serialization.Encoding.PEM).decode(),
                'root': root_pem, 'chain': '', 'server_name': identity['server_name']}
    return key, root, identity, issue


def test_bootstrap_verifies_logical_name_and_root_before_credentials(tmp_path, authority):
    """
    GIVEN the native enrollment v2 case configured with now and server key.
    WHEN thread.start() runs.
    THEN result['root'] equals identity['root'] and requests equals ['/pairing/v3/root',
      '/pairing/v3/version'].
    """
    key, root, identity, _ = authority
    now = datetime.now(timezone.utc)
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'server')])).issuer_name(root.subject).public_key(server_key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), True)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(identity['server_name'])]), False).sign(key, hashes.SHA256()))
    (tmp_path/'server.pem').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path/'key.pem').write_bytes(server_key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_GET(self):
            requests.append(self.path)
            body = identity['root'].encode() if self.path.endswith('/root') else json.dumps(
                {'protocol_version': 3, 'instance_id': identity['instance_id']}).encode()
            self.send_response(200); self.end_headers(); self.wfile.write(body)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path/'server.pem', tmp_path/'key.pem')
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        code = {**identity, 'endpoint': f'https://127.0.0.1:{server.server_port}'}
        result = enrollment.bootstrap(code)
        assert result['root'] == identity['root']
        assert requests == ['/pairing/v3/root', '/pairing/v3/version']
        requests.clear()
        with pytest.raises(enrollment.EnrollmentError, match='fingerprint'):
            enrollment.bootstrap({**code, 'root_spki_sha256': '0'*64})
        assert requests == ['/pairing/v3/root']
        with pytest.raises(enrollment.EnrollmentError, match='TLS certificate verification failed'):
            enrollment.bootstrap({**code, 'server_name': 'wrong.invalid'})
    finally:
        server.shutdown(); server.server_close(); thread.join()


def test_lost_response_retains_same_key_and_does_not_reprompt(tmp_path, authority, monkeypatch):
    """
    GIVEN the native enrollment v2 case configured with code and encoded.
    WHEN code.items() runs.
    THEN lost response retains same key and does not reprompt.
    """
    _, _, identity, issue = authority
    code = {**identity, 'endpoint': 'https://native.test:7446', 'authorization_id': str(uuid4()),
            'protocol_version': 3, 'secret': base64.b64encode(b'x'*32).decode(),
            'expires_at': datetime.now(timezone.utc).isoformat()}
    encoded = 'rokorag-pair:v3:' + base64.b64encode(json.dumps(code).encode()).decode()
    monkeypatch.setattr(enrollment, 'bootstrap', lambda c: {k:v for k,v in code.items() if k not in ('secret','authorization_id','expires_at')})
    calls, issued = [], {}
    class Client:
        def __init__(self, *args, **kwargs): pass
        def request(self, method, path, body=None):
            calls.append(path)
            if path == 'status': return {'active': True}
            assert path == 'enroll'
            public = x509.load_pem_x509_csr(body['csr'].encode()).public_key().public_numbers()
            if not issued:
                issued.update(public=public, result=issue(body['csr'], body['controller_id'], 'application'))
                raise TimeoutError('lost enrollment response')
            assert public == issued['public']
            return issued['result']
    monkeypatch.setattr(enrollment, 'Client', Client)
    with pytest.raises(TimeoutError): enrollment.ensure_controller(tmp_path, prompt=lambda _: encoded)
    key = (tmp_path/'key.pem').read_bytes()
    enrollment.ensure_controller(tmp_path, prompt=lambda _: pytest.fail('must not prompt after durable enrollment'))
    assert (tmp_path/'key.pem').read_bytes() == key
    assert 'secret' not in (tmp_path/'identity.json').read_text()
    assert calls == ['enroll', 'enroll', 'status']


@pytest.mark.parametrize('additional_rejections', [0, 2])
def test_explicit_repair_refreshes_rejected_pending_code_without_changing_key(tmp_path, authority, monkeypatch, additional_rejections):
    """
    GIVEN native enrollment v2 with the supplied additional rejections cases.
    WHEN enrollment.NativeRejection() runs.
    THEN explicit repair refreshes rejected pending code without changing key.
    """
    _, _, identity, issue = authority
    identity = {**identity, 'endpoint': 'https://native.test:7446', 'controller_id': str(uuid4()),
                'pending': {'authorization_id': str(uuid4()), 'secret': 'expired'}}
    enrollment.key_and_csr(tmp_path)
    original_key = (tmp_path / 'key.pem').read_bytes()
    enrollment.atomic_write(tmp_path / 'identity.json', json.dumps(identity))
    code = {**identity, 'authorization_id': str(uuid4()), 'protocol_version': 3,
            'secret': base64.b64encode(b'x' * 32).decode(), 'expires_at': datetime.now(timezone.utc).isoformat()}
    encoded = 'rokorag-pair:v3:' + base64.b64encode(json.dumps(code).encode()).decode()
    monkeypatch.setattr(enrollment, 'bootstrap', lambda _: identity)
    refreshed_attempts = []
    class Client:
        def __init__(self, *args, **kwargs): pass
        def request(self, method, path, body=None):
            if path == 'status': return {'active': True}
            if body['secret'] == 'expired': raise enrollment.NativeRejection('enroll', 401)
            refreshed_attempts.append(body['controller_id'])
            if len(refreshed_attempts) <= additional_rejections:
                raise enrollment.NativeRejection('enroll', 403)
            assert body['authorization_id'] == code['authorization_id']
            return issue(body['csr'], body['controller_id'], 'application')
    monkeypatch.setattr(enrollment, 'Client', Client)
    with pytest.raises(enrollment.NativeRejection):
        enrollment.ensure_controller(tmp_path, prompt=lambda _: pytest.fail('maintenance must not prompt'))
    enrollment.ensure_controller(tmp_path, prompt=lambda _: encoded, refresh_authorization=True)
    assert (tmp_path / 'key.pem').read_bytes() == original_key
    assert 'pending' not in json.loads((tmp_path / 'identity.json').read_text())
    assert refreshed_attempts == [identity['controller_id']] * (additional_rejections + 1)


def test_missing_key_requires_explicit_replacement(tmp_path):
    """
    GIVEN the native enrollment v2 fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN missing key requires explicit replacement.
    """
    (tmp_path/'identity.json').write_text('{"protocol_version":3}')
    with pytest.raises(enrollment.EnrollmentError, match='key is missing'):
        enrollment.ensure_controller(tmp_path, prompt=lambda _: pytest.fail('must not replace silently'))


def test_role_credential_response_cannot_substitute_another_key(tmp_path, authority):
    """
    GIVEN the native enrollment v2 case configured with credential.
    WHEN pytest.raises() runs.
    THEN role credential response cannot substitute another key.
    """
    _, _, identity, issue = authority
    identity['controller_id'] = str(uuid4())
    _, csr = enrollment.key_and_csr(tmp_path)
    credential = issue(csr, identity['controller_id'], 'indexer')
    with pytest.raises(enrollment.EnrollmentError, match='different identity'):
        enrollment.save_credential(tmp_path, identity, credential, 'console')
    enrollment.save_credential(tmp_path, identity, credential, 'indexer')


def test_native_gateway_rewrites_scheme_for_tls_upstream(authority):
    """
    GIVEN the native enrollment v2 fixtures used by this case.
    WHEN native_credentials.gateway_document() runs.
    THEN listener['address']['socket_address']['port_value'] equals 7445 and managers is
      truthy.
    """
    import yaml
    _, _, identity, _ = authority
    identity['endpoint'] = 'https://192.0.2.10:7446'
    document = yaml.safe_load(native_credentials.gateway_document(identity))
    listener = document['static_resources']['listeners'][0]
    assert listener['address']['socket_address']['port_value'] == 7445
    managers = [item['typed_config'] for chain in listener['filter_chains'] for item in chain['filters']
                if item['name'] == 'envoy.filters.network.http_connection_manager']
    assert managers
    for manager in managers:
        assert manager['scheme_header_transformation'] == {'scheme_to_overwrite': 'https'}
    cluster = document['static_resources']['clusters'][0]
    tls = cluster['transport_socket']['typed_config']
    assert tls['sni'] == identity['server_name']
    assert tls['common_tls_context']['alpn_protocols'] == ['h2']
    assert tls['common_tls_context']['validation_context']['trusted_ca']['inline_string'] == identity['root']
    assert tls['common_tls_context']['tls_certificates'][0]['private_key']['filename'] == '/run/secrets/native_key'


@pytest.mark.skipif(not os.environ.get('ROKORAG_VALIDATE_ENVOY'), reason='Opt-in validation requires a local Docker engine and pinned Envoy image.')
def test_pinned_envoy_accepts_all_native_proxy_configurations(tmp_path, authority):
    """
    GIVEN the native enrollment v2 case configured with csr and issued.
    WHEN subprocess.run() runs.
    THEN pinned envoy accepts all native proxy configurations.
    """
    import subprocess
    key, _, identity, issue = authority
    identity['endpoint'] = 'https://192.0.2.10:7446'
    csr = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'validation')])).sign(key, hashes.SHA256())
    issued = issue(csr.public_bytes(serialization.Encoding.PEM).decode(), str(uuid4()), 'console')
    (tmp_path / 'native_certificate').write_text(issued['certificate'] + identity['root'])
    (tmp_path / 'native_key').write_bytes(key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    root = Path(__file__).resolve().parents[1]
    template = json.loads((root / 'deployment/swarm/stack.template.json').read_text())
    image = template['services']['native-gateway']['image']
    command = json.loads(os.environ.get('ROKORAG_ENVOY_DOCKER_COMMAND', '["docker"]'))
    mount = tmp_path.resolve().as_posix()
    if command[0].lower() == 'wsl.exe':
        mount = subprocess.check_output(command[:-1] + ['wslpath', '-a', mount], text=True).strip()
    for role in ('application',):
        (tmp_path / 'envoy.yaml').write_bytes(native_credentials.gateway_document(identity))
        result = subprocess.run(command + ['run', '--rm', '--network', 'none', '--pull', 'never',
            '--mount', f'type=bind,source={mount},target=/run/secrets,readonly', image,
            '--mode', 'validate', '-c', '/run/secrets/envoy.yaml'],
            capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, f'{role}: {result.stdout}\n{result.stderr}'


def test_only_gateway_has_credentials_and_repeated_attach_is_idempotent(authority):
    """
    GIVEN the native enrollment v2 case configured with stack and assets.
    WHEN native_credentials.attach_runtime() runs.
    THEN only gateway has credentials and repeated attach is idempotent.
    """
    _, _, identity, _ = authority
    identity.update(endpoint='https://windows.test:7446', controller_id=str(uuid4()))
    config = {'stack':'test', 'native_agent':True, 'native_pairing':{'protocol_version':3,
        'identity':identity,'credential':{'key':'key-v1','certificate':'cert-v1'}}}
    stack = {'services':{'native-gateway':{}, 'rokorag':{}, 'indexing-worker':{}},'secrets':{},'configs':{}}
    assets = {}
    native_credentials.attach_runtime(config,stack,assets)
    native_credentials.attach_runtime(config,stack,assets)
    assert len(stack['services']['native-gateway']['secrets']) == 2
    assert 'secrets' not in stack['services']['rokorag']
    assert 'secrets' not in stack['services']['indexing-worker']
    assert len(assets) == 1
    import yaml
    doc = yaml.safe_load(next(iter(assets.values())))
    routes = doc['static_resources']['listeners'][0]['filter_chains'][0]['filters'][0]['typed_config']['route_config']['virtual_hosts'][0]['routes']
    assert routes[-1]['direct_response']['status'] == 403
    assert all('/pairing' not in str(route) for route in routes)


def test_deployment_orders_enrollment_before_images_and_database():
    """
    GIVEN the native enrollment v2 case configured with workflow and steps.
    WHEN steps.index() runs.
    THEN the expected value is truthy and intersection() is false or empty.
    """
    from scripts.deployment.deploy_workflow import DeploymentWorkflow
    from scripts.deployment.requests import DeploymentRequest
    workflow = DeploymentWorkflow(DeploymentRequest('setup', Path('unused')), object())
    steps = [step.key for step in workflow.steps()]
    assert steps.index('swarm ready') < steps.index('Native enrollment') < steps.index('images') < steps.index('database')
    assert not {'pairing', 'workload registration', 'refresh trust'}.intersection(steps)


@pytest.mark.skipif(not os.environ.get('ROKORAG_VALIDATE_ENVOY'), reason='Requires Go and Docker for the real TLS gateway test.')
@pytest.mark.parametrize('audit_status', ['0', '16', '14', 'missing-route'])
def test_gateway_forwards_authenticated_http_and_grpc_and_denies_enrollment(tmp_path, authority, audit_status):
    """
    GIVEN native enrollment v2 with the supplied audit status cases.
    WHEN subprocess.run() runs.
    THEN gateway forwards authenticated HTTP and grpc and denies enrollment.
    """
    import subprocess
    import time
    key, root_cert, identity, issue = authority
    root = Path(__file__).resolve().parents[1]
    now = datetime.now(timezone.utc)
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    server = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Native test server')])).issuer_name(root_cert.subject)
        .public_key(server_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(identity['server_name'])]), False)
        .sign(key, hashes.SHA256()))
    (tmp_path/'server.pem').write_bytes(server.public_bytes(serialization.Encoding.PEM))
    (tmp_path/'server-key.pem').write_bytes(server_key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (tmp_path/'root.pem').write_text(identity['root'])
    _, csr = enrollment.key_and_csr(tmp_path)
    issued = issue(csr, str(uuid4()), 'application')
    (tmp_path/'native_certificate').write_text(issued['certificate'])
    (tmp_path/'native_key').write_bytes((tmp_path/'key.pem').read_bytes())
    identity['endpoint'] = 'https://native-test:7446'
    gateway = native_credentials.gateway_document(identity)
    if audit_status == 'missing-route':
        gateway = gateway.replace(b'/rokorag.native.v1.Audit/Submit', b'/rokorag.native.v1.Audit/Disabled')
    (tmp_path/'envoy.yaml').write_bytes(gateway)
    env = {**os.environ, 'GOOS':'linux', 'GOARCH':'amd64', 'CGO_ENABLED':'0'}
    for source, output in [('tests/fixtures/native_gateway_server.go','server'), ('deployment/swarm/secret-entrypoint.go','probe')]:
        subprocess.run(['go','build','-o',str(tmp_path/output),str(root/source)], env=env, check=True, timeout=60)
    command = json.loads(os.environ.get('ROKORAG_ENVOY_DOCKER_COMMAND', '["docker"]'))
    mount = tmp_path.resolve().as_posix()
    if command[0].lower() == 'wsl.exe':
        mount = subprocess.check_output(command[:-1]+['wslpath','-a',mount], text=True).strip()
    gateway_service = json.loads((root/'deployment/swarm/stack.template.json').read_text())['services']['native-gateway']
    image = gateway_service['image']
    name = 'rokorag-gateway-test-' + uuid4().hex
    def docker(*args):
        return subprocess.run(command+list(args), capture_output=True, text=True, timeout=60)
    try:
        assert docker('network','create',name).returncode == 0
        assert docker('run','-d','--user','0:0','--name',name+'-native','--network',name,'--network-alias','native-test',
            '-e','AUDIT_STATUS=' + ('0' if audit_status == 'missing-route' else audit_status),
            '--mount',f'type=bind,source={mount},target=/fixture,readonly','--entrypoint','/fixture/server',image).returncode == 0
        assert docker('run','-d','--user',gateway_service['user'],'--name',name+'-gateway','--network',name,
            '--cap-drop','ALL','--security-opt','no-new-privileges','--entrypoint',gateway_service['entrypoint'][0],
            '--mount',f'type=bind,source={mount},target=/run/secrets,readonly',image,'-c','/run/secrets/envoy.yaml').returncode == 0
        for attempt in range(3):
            result = docker('run','--rm','--network',name,'--mount',f'type=bind,source={mount},target=/fixture,readonly',
                '--entrypoint','/fixture/probe',image,'--probe-gateway',f'http://{name}-gateway:7445')
            if result.returncode == 0 or 'Native audit check failed:' in result.stdout: break
            time.sleep(1)
        if audit_status == '0':
            assert result.returncode == 0, result.stdout + result.stderr + docker('logs',name+'-gateway').stderr + docker('logs',name+'-gateway').stdout + docker('logs',name+'-native').stderr
            assert 'audit recording confirmed:' in result.stdout
        else:
            assert result.returncode != 0
            expected = {'16': 'rejected the application identity', '14': 'Windows audit recording unavailable',
                        'missing-route': 'audit access denied'}[audit_status]
            assert expected in result.stdout, result.stdout + result.stderr
    finally:
        docker('rm','-f',name+'-gateway',name+'-native')
        docker('network','rm',name)
