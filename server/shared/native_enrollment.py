"""Protocol 3: pinned CA bootstrap and persistent, host-owned controller identity.

No Docker, database, environment-secret or command-line-secret dependencies.
"""
from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID


class EnrollmentError(ValueError):
    pass


class NativeConnectionError(EnrollmentError):
    """Transport diagnostic constructed without credentials or remote response text."""


class NativeRejection(EnrollmentError):
    def __init__(self, operation, status):
        self.status = status
        super().__init__(f'Native rejected {operation} (HTTP {status}). Check enrollment/revocation status on Native.')


def connection_error(address, error):
    """Describe transport failures without exposing response bodies or credentials."""
    parsed = endpoint(address)
    host = f'[{parsed.hostname}]' if ':' in parsed.hostname else parsed.hostname
    target = f'https://{host}:{parsed.port or 443}'
    if isinstance(error, ssl.SSLCertVerificationError):
        reason = 'TLS certificate verification failed. Check the saved Native identity, certificate validity, and system clocks.'
    elif isinstance(error, ssl.SSLError):
        reason = 'TLS negotiation failed. Check the Native HTTPS listener and certificate configuration.'
    elif isinstance(error, socket.gaierror):
        reason = (f"Host not found: '{parsed.hostname}' could not be resolved. "
                  'For Docker deployments, check DNS inside the container; '
                  "containers do not inherit the Docker host's /etc/hosts entries.")
    elif isinstance(error, TimeoutError):
        reason = 'Connection or response timed out. Check that Native is running and routing and firewall rules allow this port.'
    elif isinstance(error, ConnectionRefusedError):
        reason = 'Connection refused. Check that Native is running and listening on this port.'
    elif getattr(error, 'errno', None) in (errno.EHOSTUNREACH, errno.ENETUNREACH):
        reason = 'No route to Native. Check the endpoint address, network gateway, and firewall rules.'
    else:
        reason = 'Connection failed or was interrupted. Check Native availability, routing, and firewall rules.'
    return NativeConnectionError(f'Cannot connect to Native at {target}: {reason}')


def read_pairing_code(message):
    from shared.secret_input import read_secret
    print(
        '\nGenerate a pairing code on the Windows Native Agent machine:\n'
        '  1. Make sure the Native Agent is running.\n'
        '  2. Open PowerShell as Administrator in the extracted release bundle folder.\n'
        '  3. Run:\n'
        '     .\\scripts\\create-pairing-code.ps1 -agentendpoint https://<windows-host>:7446\n'
        '     Replace <windows-host> with a hostname or IP reachable from this Docker host.\n'
        '     If running from the Native source repository, use the same command from its root.\n'
        '  4. Copy the complete code beginning with rokorag-pair:v3: and paste it below.\n'
        '     Press Enter to submit. The code is hidden and expires after 30 minutes.\n',
        flush=True,
    )
    try:
        return read_secret(message)
    except (ValueError, EOFError) as error:
        raise EnrollmentError(str(error)) from None


def prompt_authorization(prompt, message):
    while True:
        # EOF, unavailable terminals, and cancellation must escape the retry loop.
        value = prompt(message)
        try:
            print('Checking pairing code…', flush=True)
            code = decode_code(value)
            print('Connecting to Native…', flush=True)
            return code, bootstrap(code)
        except EnrollmentError as error:
            print(f'Pairing failed: {error}', flush=True)
            print('Paste another pairing code to retry, or press Ctrl+C to cancel.', flush=True)


def endpoint(value):
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise EnrollmentError('Use an HTTPS Native endpoint without a path, credentials or query.')
    return parsed


def decode_code(value):
    try:
        if not isinstance(value, str):
            raise ValueError()
        value = value.strip()
        if len(value) > 8192 or not value.startswith('rokorag-pair:v3:'):
            raise ValueError()
        code = json.loads(base64.b64decode(value.split(':', 2)[2], validate=True))
        endpoint(code['endpoint'])
        instance = str(UUID(code['instance_id']))
        if (code['protocol_version'] != 3 or UUID(code['authorization_id']).int == 0
                or len(bytes.fromhex(code['root_spki_sha256'])) != 32
                or code['server_name'] != f'native-{instance}.rokorag.invalid'
                or len(base64.b64decode(code['secret'], validate=True)) != 32):
            raise ValueError()
        datetime.fromisoformat(code['expires_at'].replace('Z', '+00:00'))
        return code
    except (ValueError, KeyError, TypeError):
        raise EnrollmentError('Invalid pairing code. Create a code using the matching Native release.') from None


def protect_directory(directory):
    directory = Path(directory)
    if directory.is_symlink():
        raise EnrollmentError('Identity directory cannot be a symbolic link.')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != 'nt':
        if directory.stat().st_uid != os.geteuid():
            raise EnrollmentError('Identity directory belongs to another account.')
        directory.chmod(0o700)
    return directory


def atomic_write(path, content):
    path = Path(path)
    if not path.parent.exists():
        protect_directory(path.parent)
    if path.is_symlink():
        raise EnrollmentError('Identity files cannot be symbolic links.')
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as output:
            output.write(content.encode() if isinstance(content, str) else content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        if os.name != 'nt':
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


@contextlib.contextmanager
def installation_lock(directory):
    import fcntl
    directory = protect_directory(directory)
    fd = os.open(directory / 'maintenance.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise EnrollmentError('Another setup or maintenance process owns this installation.') from None
        yield


class VerifiedConnection(http.client.HTTPSConnection):
    """Connect to a routable address, authenticate a separate pinned logical name."""
    def __init__(self, address, server_name, context):
        parsed = endpoint(address)
        super().__init__(parsed.hostname, parsed.port or 443, timeout=15, context=context)
        self.server_name = server_name

    def connect(self):
        raw = socket.create_connection((self.host, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.server_name)
        except BaseException:
            raw.close()
            raise


class Client:
    def __init__(self, identity, directory=None, *, authenticate=True):
        self.identity = identity
        self.context = ssl.create_default_context(cadata=identity['root'])
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        if authenticate:
            if directory is None:
                raise EnrollmentError('Credential directory is required.')
            self.context.load_cert_chain(Path(directory) / 'client.pem', Path(directory) / 'key.pem')

    def connection(self):
        return VerifiedConnection(self.identity['endpoint'], self.identity['server_name'], self.context)

    def exchange(self, method, path, body=None, *, limit=1024 * 1024):
        connection = self.connection()
        try:
            connection.request(method, path, json.dumps(body) if body is not None else None,
                               {'Content-Type': 'application/json'})
            response = connection.getresponse()
            data = response.read(limit + 1)
            if len(data) > limit:
                raise EnrollmentError('Native response exceeds the size limit.')
            return response.status, data
        except (OSError, http.client.HTTPException) as error:
            raise connection_error(self.identity['endpoint'], error) from None
        finally:
            connection.close()

    def request(self, method, path, body=None):
        status, data = self.exchange(method, '/pairing/v3/' + path, body)
        if status not in (200, 201):
            # Never echo server bodies or enrollment input into logs.
            raise NativeRejection(path.split('/')[0], status)
        return json.loads(data)


def bootstrap(code):
    parsed = endpoint(code['endpoint'])
    # Unauthenticated fetch carries no secret; redirects are deliberately unsupported.
    connection = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443,
        context=ssl._create_unverified_context(), timeout=15)
    try:
        connection.request('GET', '/pairing/v3/root')
        response = connection.getresponse()
        pem = response.read(16385)
        if response.status != 200 or len(pem) > 16384:
            raise EnrollmentError('Cannot retrieve the Native public root.')
    except (OSError, http.client.HTTPException) as error:
        raise connection_error(code['endpoint'], error) from None
    finally:
        connection.close()
    root = x509.load_pem_x509_certificate(pem)
    spki = root.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if not hmac.compare_digest(hashlib.sha256(spki).hexdigest(), code['root_spki_sha256'].lower()):
        raise EnrollmentError('Native root fingerprint does not match the pairing code. No secret was sent.')
    if not root.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
        raise EnrollmentError('Pairing requires a CA certificate, not a serving certificate.')
    identity = {key: code[key] for key in ('endpoint', 'instance_id', 'server_name', 'root_spki_sha256')}
    identity['root'] = pem.decode('ascii')
    identity['protocol_version'] = 3
    version = Client(identity, authenticate=False).request('GET', 'version')
    if version.get('protocol_version') != 3 or version.get('instance_id') != code['instance_id']:
        raise EnrollmentError('Native protocol or instance does not match this installer.')
    return identity


def key_and_csr(directory):
    directory = protect_directory(directory)
    path = directory / 'key.pem'
    if not path.exists():
        if (directory / 'client.pem').exists():
            raise EnrollmentError('Private key is missing. Explicit administrator replacement is required.')
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        atomic_write(path, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    else:
        key = serialization.load_pem_private_key(path.read_bytes(), None)
    csr = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'RokoRAG')])).sign(key, hashes.SHA256())
    return key, csr.public_bytes(serialization.Encoding.PEM).decode()


def save_credential(directory, identity, credential, role):
    cert = x509.load_pem_x509_certificate(credential['certificate'].encode())
    key = serialization.load_pem_private_key((directory / 'key.pem').read_bytes(), None)
    public = lambda value: value.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    # Stable protocol-3 certificate URI; no SPIRE service is involved.
    expected = f"spiffe://rokorag.local/controller/{identity['controller_id']}/role/{role}"
    if (public(cert.public_key()) != public(key.public_key()) or credential['controller_id'] != identity['controller_id']
            or cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.UniformResourceIdentifier) != [expected]
            or ExtendedKeyUsageOID.CLIENT_AUTH not in cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
            or credential['root'] != identity['root'] or credential['server_name'] != identity['server_name']):
        raise EnrollmentError('Native returned a credential for a different identity.')
    atomic_write(directory / 'client.pem', credential['certificate'] + '\n' + credential['chain'])


def due(path, days):
    return not path.exists() or x509.load_pem_x509_certificate(path.read_bytes()).not_valid_after_utc <= datetime.now(timezone.utc) + timedelta(days=days)


def ensure_controller(directory, *, prompt=read_pairing_code, compatibility=None, refresh_authorization=False):
    directory = protect_directory(directory)
    complete_replacement(directory)
    metadata = directory / 'identity.json'
    if metadata.exists():
        identity = json.loads(metadata.read_text())
        if identity.get('protocol_version') != 3:
            raise EnrollmentError('Saved pairing uses the old protocol. Run maintain --pair-again with a new Native pairing code; application data is preserved.')
        if not (directory / 'key.pem').exists():
            raise EnrollmentError('Saved controller key is missing. Authorize explicit replacement on Native; application data is intact.')
    else:
        code, identity = prompt_authorization(prompt, 'Paste the Native pairing code (input hidden): ')
        refresh_authorization = True
        identity['controller_id'] = str(uuid4())
        key_and_csr(directory)
        # Persist recovery input before making the enrollment request. Root-only;
        # delete the authorization secret after durable completion.
        identity['pending'] = {'authorization_id': code['authorization_id'], 'secret': code['secret']}
        atomic_write(metadata, json.dumps(identity))
    if compatibility is not None:
        compatibility(identity)
    key, csr = key_and_csr(directory)
    public_client = Client(identity, authenticate=False)
    if identity.get('pending'):
        def enroll():
            return public_client.request('POST', 'enroll', {**identity['pending'], 'controller_id': identity['controller_id'], 'csr': csr})
        while True:
            try:
                result = enroll()
                break
            except NativeRejection as error:
                if not refresh_authorization or error.status not in (401, 403):
                    raise
            # Explicit interactive re-pair only. A maintenance timer never asks
            # for authorization or discards the key after a network failure.
            code, verified = prompt_authorization(prompt, 'Saved authorization was rejected. Paste a new Native pairing code (input hidden): ')
            if any(verified[field] != identity[field] for field in ('instance_id', 'root_spki_sha256', 'server_name')):
                raise EnrollmentError('Replacement authorization is for a different Native identity.')
            identity['endpoint'] = verified['endpoint']
            if compatibility is not None:
                compatibility(identity)
            identity['pending'] = {'authorization_id': code['authorization_id'], 'secret': code['secret']}
            atomic_write(metadata, json.dumps(identity))
            public_client = Client(identity, authenticate=False)
        save_credential(directory, identity, result, 'application')
        del identity['pending']
        atomic_write(metadata, json.dumps(identity))
    if due(directory / 'client.pem', 30):
        challenge = public_client.request('POST', 'challenge/' + identity['controller_id'])
        message = base64.b64decode(challenge['message'], validate=True)
        expected = f"rokorag-renew:v3:{identity['instance_id']}:{identity['controller_id']}:{challenge['challenge_id']}".encode()
        if message != expected:
            raise EnrollmentError('Native renewal challenge has the wrong context.')
        signature = key.sign(message, padding.PKCS1v15(), hashes.SHA256())
        result = public_client.request('POST', 'renew', {'controller_id': identity['controller_id'],
            'challenge_id': challenge['challenge_id'], 'signature': base64.b64encode(signature).decode()})
        save_credential(directory, identity, result, 'application')
    Client(identity, directory).request('GET', 'status')
    return identity


def complete_replacement(directory):
    """Finish a previously authorized identity switch before using any key."""
    directory = Path(directory)
    marker = directory / 'replacement-ready'
    if not marker.exists():
        return
    staged = directory / 'replacement'
    # The marker is committed only after the application credential is durable.
    # Keep the staged copy until all atomic file replacements have completed.
    for role in ('',):
        source, target = staged / role, protect_directory(directory / role)
        for filename in ('key.pem', 'client.pem'):
            atomic_write(target / filename, (source / filename).read_bytes())
    atomic_write(directory / 'identity.json', (staged / 'identity.json').read_bytes())
    marker.unlink()
    # No old credentials are retained after a successful explicit replacement.
    import shutil
    shutil.rmtree(staged)


def replace_controller(directory, *, prompt=read_pairing_code, compatibility=None):
    """Explicit admin-authorized enrollment; caller must hold installation lock."""
    directory = protect_directory(directory)
    if (directory / 'replacement-ready').exists():
        complete_replacement(directory)
        return
    staged = protect_directory(directory / 'replacement')
    identity = ensure_controller(staged, prompt=prompt, compatibility=compatibility, refresh_authorization=True)
    atomic_write(directory / 'replacement-ready', 'ready\n')
    complete_replacement(directory)
