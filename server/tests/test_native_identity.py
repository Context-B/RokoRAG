# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import base64
import contextlib
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import ssl
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from scripts import installer
from deployment import native_identity


def make_identity():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Agent test')])
    now = datetime.now(timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
                   .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=True)
                   .sign(key, hashes.SHA256()))
    der = certificate.public_bytes(serialization.Encoding.DER)
    identity = native_identity.NativeIdentity(ssl.DER_cert_to_PEM_cert(der), hashlib.sha256(der).hexdigest())
    return identity, key


class NativeIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.identity, cls.key = make_identity()

    def test_discovery_validates_protocol_port_and_certificate(self):
        """
        GIVEN the native identity case configured with metadata and executable.
        WHEN native_identity.discover_identity() runs.
        THEN native_identity.discover_identity() equals self.identity.
        """
        metadata = {'protocol_version': 1, 'process_id': 123, 'management_port': 7443,
                    'certificate_der': base64.b64encode(ssl.PEM_cert_to_DER_cert(self.identity.certificate_pem)).decode()}
        executable = Path(__file__)
        for changes, valid in [({}, True), ({'protocol_version': True}, False),
                               ({'management_port': 7555}, False), ({'process_id': 0}, False),
                               ({'certificate_der': 'not-base64'}, False),
                               ({'certificate_der': base64.b64encode(b'invalid cert').decode()}, False)]:
            with self.subTest(changes=changes), patch.object(native_identity.os, 'name', 'nt'), patch.object(native_identity.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=json.dumps(metadata | changes))):
                if valid:
                    self.assertEqual(native_identity.discover_identity('https://localhost:7443', executable, 'development-process'), self.identity)
                else:
                    with self.assertRaisesRegex(ValueError, 'invalid local certificate'):
                        native_identity.discover_identity('https://localhost:7443', executable, 'development-process')

    def test_failed_local_authentication_never_accepts_returned_certificate(self):
        """
        GIVEN the native identity case configured with executable.
        WHEN native_identity.discover_identity() runs.
        THEN failed local authentication never accepts returned certificate.
        """
        executable = Path(__file__)
        with patch.object(native_identity.os, 'name', 'nt'), patch.object(native_identity.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stdout='untrusted data', stderr='private diagnostics')):
            with self.assertRaisesRegex(ValueError, 'Cannot authenticate'):
                native_identity.discover_identity('https://localhost:7443', executable, 'development-process')

    def test_management_requires_verified_identity(self):
        """
        GIVEN the native identity fixtures used by this case.
        WHEN installer.check_native_health() runs.
        THEN management requires verified identity.
        """
        with patch.object(installer, 'build_opener') as opener:
            with self.assertRaisesRegex(ValueError, 'verified local Native Agent identity'):
                installer.check_native_health('https://localhost:7443')
            opener.assert_not_called()

    @contextlib.contextmanager
    def tls_server(self, status=200):
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(status)
                if status == 302:
                    self.send_header('Location', 'https://localhost:1/stolen')
                self.end_headers()
                self.wfile.write(b'Healthy')
            def log_message(self, *args):
                pass
        with tempfile.TemporaryDirectory() as directory:
            certificate = Path(directory) / 'certificate.pem'
            keyfile = Path(directory) / 'key.pem'
            certificate.write_text(self.identity.certificate_pem)
            keyfile.write_bytes(self.key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certificate, keyfile)
            with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
                server.socket = context.wrap_socket(server.socket, server_side=True)
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    yield f'https://localhost:{server.server_port}', requests
                finally:
                    server.shutdown()
                    worker.join()

    def test_tls_accepts_registered_certificate_and_rejects_substitution_before_http(self):
        """
        GIVEN the native identity fixtures used by this case.
        WHEN installer.check_native_health() runs.
        THEN TLS accepts registered certificate and rejects substitution before HTTP.
        """
        other, _ = make_identity()
        with self.tls_server() as (endpoint, requests):
            installer.check_native_health(endpoint, self.identity)
            self.assertEqual(requests, ['/management/health/ready'])
            requests.clear()
            for identity in [other, native_identity.NativeIdentity(self.identity.certificate_pem, '0' * 64)]:
                with self.subTest(fingerprint=identity.fingerprint), self.assertRaisesRegex(ValueError, 'certificate is not trusted'):
                    installer.check_native_health(endpoint, identity)
                self.assertEqual(requests, [])

    def test_tls_does_not_follow_redirects(self):
        """
        GIVEN the native identity fixtures used by this case.
        WHEN self.tls_server() runs.
        THEN TLS does not follow redirects.
        """
        with self.tls_server(status=302) as (endpoint, requests):
            with self.assertRaisesRegex(ValueError, 'HTTP 302'):
                installer.check_native_health(endpoint, self.identity)
            self.assertEqual(requests, ['/management/health/ready'])


@unittest.skipUnless(os.name == 'nt' and os.environ.get('ROKORAG_TEST_NATIVE_HOST') and os.environ.get('ROKORAG_TEST_NATIVE_DATA'),
                     'Requires a built Windows Native Agent and an isolated test data directory')
class NativeIdentityIntegrationTests(unittest.TestCase):
    def test_pipe_owned_by_another_process_is_rejected(self):
        # This process owns the TCP listener; a child attempts to impersonate its identity pipe.
        """
        GIVEN the native identity fixtures used by this case.
        WHEN impostor.stdout.readline() runs.
        THEN pipe owned by another process is rejected.
        """
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            script = r'''
$ErrorActionPreference = 'Stop'
$pipe = [IO.Pipes.NamedPipeServerStream]::new('RokoRAG.Agent.Identity.PARENT_PID', [IO.Pipes.PipeDirection]::Out)
try {
    [Console]::Out.WriteLine('ready')
    $pipe.WaitForConnection()
    [Threading.Thread]::Sleep(15000)
} finally { $pipe.Dispose() }
'''.replace('PARENT_PID', str(os.getpid()))
            with subprocess.Popen(['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  creationflags=subprocess.CREATE_NO_WINDOW) as impostor:
                try:
                    self.assertEqual(impostor.stdout.readline().strip(), 'ready')
                    with self.assertRaisesRegex(ValueError, 'Cannot authenticate'):
                        native_identity.discover_identity(f'https://localhost:{port}', Path(sys.executable), 'development-process')
                finally:
                    impostor.terminate()
                    impostor.wait(timeout=10)

    def test_running_agent_identity_and_readiness(self):
        """
        GIVEN the native identity case configured with executable and data directory.
        WHEN self.fail() runs.
        THEN management('GET', '', authorized=False)[0] equals 401 and code equals 201.
        """
        executable = Path(os.environ['ROKORAG_TEST_NATIVE_HOST']).resolve()
        data_directory = Path(os.environ['ROKORAG_TEST_NATIVE_DATA']).absolute()
        with socket.socket() as reservation, socket.socket() as grpc_reservation, socket.socket() as pairing_reservation:
            reservation.bind(('127.0.0.1', 0))
            grpc_reservation.bind(('127.0.0.1', 0))
            pairing_reservation.bind(('127.0.0.1', 0))
            port, grpc_port = reservation.getsockname()[1], grpc_reservation.getsockname()[1]
            pairing_port = pairing_reservation.getsockname()[1]
        with tempfile.TemporaryFile() as log, subprocess.Popen([str(executable), f'--Agent:DataDirectory={data_directory}',
                               f'--Agent:Endpoints:ManagementPort={port}', f'--Agent:Endpoints:GrpcPort={grpc_port}',
                               f'--Agent:Endpoints:RegistrationPort={pairing_port}',
                               '--Agent:Endpoints:RegistrationBindAddress=127.0.0.1'],
                              stdout=log, stderr=log,
                              creationflags=subprocess.CREATE_NO_WINDOW) as process:
            try:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        log.seek(0)
                        self.fail('Native Agent exited during startup: ' + log.read(8192).decode(errors='replace'))
                    try:
                        with socket.create_connection(('127.0.0.1', port), timeout=.2):
                            break
                    except OSError:
                        time.sleep(.1)
                else:
                    self.fail('Native Agent did not open its management listener')
                endpoint = f'https://localhost:{port}'
                identity = native_identity.discover_identity(endpoint, executable, 'development-process')
                installer.check_native_health(endpoint, identity)
                installer.check_native_capabilities(endpoint, identity)
                import ctypes
                if not ctypes.windll.shell32.IsUserAnAdmin():
                    with self.assertRaisesRegex(ValueError, 'runtime account or an elevated local administrator'):
                        native_identity.registration_operation(endpoint, executable, 'development-process',
                            {'operation': 'issue', 'agent_endpoint': f'https://localhost:{pairing_port}'})
                token = native_identity.storage_access_token(endpoint, executable, 'development-process')
                tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                tls.load_verify_locations(cadata=identity.certificate_pem)

                def management(method, path, body=None, authorized=True):
                    with contextlib.closing(installer._PinnedHTTPSConnection('localhost', port, context=tls, identity=identity, timeout=10)) as connection:
                        headers = {'Content-Type': 'application/json'}
                        if authorized:
                            headers['Authorization'] = 'Bearer ' + token
                        connection.request(method, '/management/api/v1/storage-sources' + path,
                                           body=json.dumps(body) if body is not None else None, headers=headers)
                        response = connection.getresponse()
                        content = response.read()
                        return response.status, json.loads(content) if content else None

                self.assertEqual(management('GET', '', authorized=False)[0], 401)
                with tempfile.TemporaryDirectory(prefix='rokorag-probe-source-') as source_directory:
                    revision = json.loads((data_directory / 'agent-state.json').read_text())['configurationRevision']
                    code, created = management('POST', '', {'displayName': 'integration probe', 'provider': 'LocalNtfs',
                        'locatorKind': 'LocalPath', 'configuredPath': source_directory, 'authenticationMode': 'ServiceContext',
                        'expectedConfigurationRevision': revision})
                    self.assertEqual(code, 201)
                    source_id = created['sourceId']
                    try:
                        self.assertIn('Native storage API: available.',
                            installer.check_native_storage(endpoint, identity, executable, 'development-process'))
                        code, activated = management('POST', f'/{source_id}:activate', {'expectedSourceRevision': created['revision']})
                        self.assertEqual(code, 200)
                        self.assertEqual(activated['lifecycle'], 'Active')
                        self.assertTrue(activated['status']['evidence']['enumerationSucceeded'])
                        code, configured = management('GET', f'/{source_id}')
                        self.assertIsNone(configured['status'])
                        self.assertEqual(configured['lifecycle'], 'Active')
                    finally:
                        _, current = management('GET', f'/{source_id}')
                        self.assertEqual(management('DELETE', f'/{source_id}?expectedRevision={current["revision"]}')[0], 200)
                with self.assertRaisesRegex(ValueError, 'Cannot authenticate'):
                    native_identity.discover_identity(endpoint, Path(__file__), 'development-process')
                with self.assertRaisesRegex(ValueError, 'Cannot authenticate'):
                    native_identity.discover_identity(endpoint, executable, 'windows-service')
            finally:
                process.terminate()
                process.wait(timeout=10)
