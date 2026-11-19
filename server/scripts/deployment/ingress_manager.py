"""Host-owned HTTPS lifecycle. No arbitrary commands or paths accepted from Console."""
import base64
import copy
import json
import logging
import os
from pathlib import Path
import socket
import ssl
import threading
import time
import uuid

from shared.ingress import public_urls, validate
from scripts.deployment.ingress_certificates import import_certificate, trust_bundle, certificate_info
from scripts.deployment.ingress_render import directory, dynamic

logger = logging.getLogger(__name__)


def write(path, content, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content.encode() if isinstance(content, str) else content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class Manager:
    def __init__(self, settings):
        from scripts.deployment import docker_operations as ops
        self.settings = Path(settings).resolve()
        self.config = ops.load_configuration(self.settings)
        self.root = directory(self.config)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.Lock()
        self.renewal_check = 0
        self.renewal_error = False

    def document(self, name, default=None):
        path = self.root / (name + '.json')
        return json.loads(path.read_text()) if path.exists() else default

    def save(self, name, value):
        write(self.root / (name + '.json'), json.dumps(value, indent=2))

    def status(self):
        current = json.loads(self.settings.read_text()).get('ingress')
        certificate = None
        if current:
            try:
                from cryptography import x509
                cert = self.root / 'certificates' / current['revision'] / 'chain.pem'
                if current['mode'] == 'acme':
                    chain, _ = self.acme_certificate(current)
                else:
                    chain = cert.read_bytes()
                certificate = certificate_info(x509.load_pem_x509_certificate(chain))
                if current['mode'] == 'acme':
                    if time.monotonic() - self.renewal_check > 60:
                        from scripts.deployment import docker_operations as ops
                        try:
                            output = ops.Docker(self.config).run('service', 'logs', '--since', '24h', '--tail', '100',
                                self.config['stack'] + '_traefik', check=False).lower()
                            self.renewal_error = any(term in output for term in ('unable to obtain acme', 'unable to renew', 'error renewing'))
                            self.renewal_check = time.monotonic()
                        except Exception:
                            pass
                    certificate['renewal_error'] = self.renewal_error
            except (OSError, ValueError, KeyError):
                certificate = {'warning': 'Certificate unavailable; inspect provisioning status.'}
        pending = self.document('pending')
        return {'active': current, 'pending': pending, 'proposed_urls': public_urls(pending) if pending else {}, 'job': self.document('job', {}),
                'certificate': certificate, 'urls': public_urls(current) if current else {}}

    def configure(self, payload):
        profile = validate(payload['profile'])
        previous = json.loads(self.settings.read_text()).get('ingress') or {}
        profile['revision'] = uuid.uuid4().hex
        decode = lambda key: base64.b64decode(payload.get(key, ''), validate=True)
        trust = decode('trust')
        revision = self.root / 'certificates' / profile['revision']
        if profile['mode'] == 'generated':
            from scripts.deployment.ingress_certificates import generate_certificate
            previous_ca = self.document('local-ca', {})
            ca_root = self.root / 'local-ca' / previous_ca.get('revision', 'none')
            reuse = (ca_root / 'ca.pem').exists() and not payload.get('replace_ca', False)
            chain, key, trust, ca_key = generate_certificate(profile['hostname'], profile['validity_days'],
                (ca_root / 'ca.pem').read_bytes() if reuse else b'',
                (ca_root / 'key.pem').read_bytes() if reuse else b'')
            import_certificate(profile['hostname'], chain, key, trust=trust)
            write(revision / 'chain.pem', chain)
            write(revision / 'key.pem', key)
            write(self.root / 'local-ca' / profile['revision'] / 'ca.pem', trust)
            write(self.root / 'local-ca' / profile['revision'] / 'key.pem', ca_key)
        elif profile['mode'] == 'manual':
            password = payload.get('password', '').encode() or None
            chain, key, info = import_certificate(profile['hostname'], decode('certificate'), decode('key'), password, trust, payload.get('format') == 'pfx')
            write(revision / 'chain.pem', chain)
            write(revision / 'key.pem', key)
        else:
            if profile['challenge'] == 'cloudflare':
                token = decode('dns_token').strip()
                if not token or len(token) > 4096 or any(c < 33 or c > 126 for c in token):
                    raise ValueError('Enter a Cloudflare DNS API token.')
                write(revision / 'dns-token', token)
        if trust:
            write(revision / 'ca.pem', trust)
            write(revision / 'trust-bundle.pem', trust_bundle(trust))
        self.save('pending', profile)
        self.save('job', {'state': 'configured', 'message': 'Configuration saved. Validate before applying.'})
        return self.status()

    def acme_certificate(self, profile):
        name = 'acme-staging' if profile.get('staging') else 'acme'
        state = json.loads((self.root / name / profile['revision'] / 'acme.json').read_text())
        for entry in state.get('rokorag', {}).get('Certificates', []):
            domain = entry.get('domain', {})
            if profile['hostname'] in [domain.get('main'), *domain.get('sans', [])]:
                return base64.b64decode(entry['certificate']), base64.b64decode(entry['key'])
        raise ValueError('No certificate has been issued for this hostname yet.')

    def provision_acme(self, profile):
        from scripts.deployment import docker_operations as ops
        docker = ops.Docker(self.config)
        name = 'acme-staging' if profile.get('staging') else 'acme'
        storage = self.root / name / profile['revision']
        storage.mkdir(mode=0o700, parents=True, exist_ok=True)
        # A temporary resolver requests the certificate without exposing any UI.
        # Active HTTP resolvers can request another name through a dynamic router.
        current = json.loads(self.settings.read_text()).get('ingress')
        if not (storage / 'acme.json').exists():
            previous = self.root / name / current['revision'] / 'acme.json' if current and current.get('mode') == 'acme' else None
            state = json.loads(previous.read_text()) if previous and previous.exists() and current.get('email') == profile['email'] else {}
            # Reuse the account, but require fresh issuance to validate newly
            # supplied DNS credentials instead of accepting a cached certificate.
            if 'rokorag' in state:
                state['rokorag']['Certificates'] = []
            write(storage / 'acme.json', json.dumps(state))
        running_http = (current and current.get('mode') == 'acme' and current.get('challenge') == 'http')
        route = {'http': {'routers': {'certificate-probe': {'rule': f'Host(`{profile["hostname"]}`)',
                 'entryPoints': ['certificate-probe'], 'service': 'noop@internal', 'tls': {'certResolver': 'rokorag'}}}}}
        probe = self.root / 'probe'
        probe.mkdir(mode=0o700, exist_ok=True)
        probe_file = probe / 'request.yml'
        write(probe_file, json.dumps(route))
        container = self.config['stack'] + '-certificate-probe'
        if running_http and profile['challenge'] == 'http':
            if profile.get('staging') or current['email'] != profile['email']:
                raise ValueError('An HTTP ACME resolver already owns port 80. Use DNS validation for staging/account changes while it is active.')
            # Existing resolver watches this directory. The probe entrypoint is
            # private and configured in the active Traefik instance.
            active_probe = self.root / 'dynamic' / 'request.yml'
            write(active_probe, json.dumps(route))
        else:
            active_probe = None
            # First setup has not selected identity settings or enrolled Native
            # yet. Issuance needs only the pinned gateway image.
            image = self.config.get('images', {}).get('traefik') or json.loads(ops.TEMPLATE.read_text())['services']['traefik']['image']
            args = ['run', '-d', '--name', container, '--network', 'bridge',
                    '--mount', f'type=bind,source={storage},target=/acme',
                    '--mount', f'type=bind,source={probe},target=/config,readonly']
            flags = ['--providers.file.filename=/config/request.yml', '--entrypoints.certificate-probe.address=:8443',
                     '--certificatesresolvers.rokorag.acme.email=' + profile['email'],
                     '--certificatesresolvers.rokorag.acme.storage=/acme/acme.json']
            if profile.get('staging'):
                flags.append('--certificatesresolvers.rokorag.acme.caserver=https://acme-staging-v02.api.letsencrypt.org/directory')
            if profile['challenge'] == 'http':
                args += ['-p', '80:80']
                flags += ['--entrypoints.acme.address=:80', '--certificatesresolvers.rokorag.acme.httpchallenge.entrypoint=acme']
            else:
                revision = self.root / 'certificates' / profile['revision']
                args += ['--mount', f'type=bind,source={revision},target=/dns,readonly', '-e', 'CF_DNS_API_TOKEN_FILE=/dns/dns-token']
                flags += ['--certificatesresolvers.rokorag.acme.dnschallenge.provider=cloudflare']
            docker.run(*args, image, *flags)
        try:
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                try:
                    if active_probe:
                        # Copy a snapshot; only the active Traefik writes its
                        # own state. New revisions always get separate storage.
                        current_state = self.root / 'acme' / current['revision'] / 'acme.json'
                        write(storage / 'acme.json', current_state.read_bytes())
                    chain, key = self.acme_certificate(profile)
                    if not profile.get('staging'):
                        import_certificate(profile['hostname'], chain, key)
                    return
                except (OSError, ValueError, KeyError):
                    time.sleep(2)
            raise ValueError('ACME did not issue a certificate within five minutes. Check DNS, credentials, and port 80 reachability for HTTP validation.')
        finally:
            if active_probe:
                active_probe.unlink(missing_ok=True)
            else:
                docker.run('rm', '-f', container, check=False)

    def validate_pending(self):
        profile = validate(self.document('pending'))
        if profile['mode'] == 'acme':
            self.provision_acme(profile)
        else:
            root = self.root / 'certificates' / profile['revision']
            trust = (root / 'ca.pem').read_bytes() if (root / 'ca.pem').exists() else b''
            import_certificate(profile['hostname'], (root / 'chain.pem').read_bytes(), (root / 'key.pem').read_bytes(), trust=trust)
        # Do not infer success from a certificate alone: resolve the chosen name
        # on the deployment host before accepting a switch of public addresses.
        socket.getaddrinfo(profile['hostname'], 443)
        self.save('validated', profile)
        self.save('job', {'state': 'validated', 'message': 'Staging test passed; select production and validate again before applying.' if profile.get('staging') else 'Certificate and configuration validated. Ready to apply.', 'revision': profile['revision']})
        return self.status()

    def verify(self, profile):
        trust = self.root / 'trust' / 'bundle.pem'
        context = ssl.create_default_context(cafile=str(trust) if trust.exists() else None)
        deadline = time.monotonic() + 90
        while True:
            try:
                with socket.create_connection((profile['hostname'], 443), timeout=5) as raw:
                    with context.wrap_socket(raw, server_hostname=profile['hostname']) as tls:
                        from cryptography import x509
                        from cryptography.hazmat.primitives import hashes
                        chain = self.acme_certificate(profile)[0] if profile['mode'] == 'acme' else (self.root / 'certificates' / profile['revision'] / 'chain.pem').read_bytes()
                        expected = x509.load_pem_x509_certificate(chain).fingerprint(hashes.SHA256())
                        if x509.load_der_x509_certificate(tls.getpeercert(binary_form=True)).fingerprint(hashes.SHA256()) != expected:
                            raise ValueError('The gateway has not loaded the requested certificate.')
                        from urllib.parse import urlsplit
                        authority = urlsplit(public_urls(profile)['CONSOLE_PUBLIC_URL']).netloc
                        tls.sendall(f'GET /health HTTP/1.1\r\nHost: {authority}\r\nConnection: close\r\n\r\n'.encode())
                        if b' 200 ' not in tls.recv(1024).split(b'\r\n')[0]:
                            raise ValueError('HTTPS Console health check did not return 200.')
                return
            except (OSError, ValueError):
                if time.monotonic() >= deadline:
                    raise ValueError('HTTPS verification failed. Use the CLI recovery command; HTTP was not re-enabled.') from None
                time.sleep(2)

    def activate_files(self, profile):
        from scripts.deployment import docker_operations as ops
        root = self.root / 'certificates' / profile['revision']
        for name in ('dynamic', 'certificates', 'acme', 'dns', 'trust'):
            (self.root / name).mkdir(mode=0o700, exist_ok=True)
        os.chmod(self.root / 'trust', 0o755)
        if (root / 'trust-bundle.pem').exists():
            write(self.root / 'trust' / 'bundle.pem', (root / 'trust-bundle.pem').read_bytes(), 0o644)
        else:
            (self.root / 'trust' / 'bundle.pem').unlink(missing_ok=True)
        if profile['mode'] == 'acme' and profile['challenge'] == 'cloudflare':
            write(self.root / 'dns' / 'token', (root / 'dns-token').read_bytes())
        proof = self.root / 'control' / 'bootstrap'
        if not proof.exists():
            import secrets
            write(proof, secrets.token_hex(32))
        write(self.root / 'dynamic' / 'tls.yml', dynamic(profile, proof.read_text()))
        write(self.root / 'dynamic' / 'navigation.yml', (ops.ROOT / 'deployment/traefik/dynamic.yml').read_bytes())
        if profile['mode'] == 'generated':
            self.save('local-ca', {'revision': profile['revision']})
            write(self.root / 'local-ca.pem', (root / 'ca.pem').read_bytes(), 0o644)

    def apply(self, recovery=False):
        from scripts.deployment import docker_operations as ops
        from shared.native_enrollment import installation_lock
        from scripts.deployment.installation_paths import installation_directory
        profile = self.document('previous') if recovery else self.document('pending')
        profile = validate(profile)
        if profile.get('staging'):
            raise ValueError('Staging certificates cannot be activated.')
        if not recovery and profile != self.document('validated'):
            raise ValueError('Validate the pending configuration before applying.')
        # Validation may have happened days ago. Never activate an expired or
        # replaced upload simply because a previous validation succeeded.
        if profile['mode'] != 'acme':
            root = self.root / 'certificates' / profile['revision']
            import_certificate(profile['hostname'], (root / 'chain.pem').read_bytes(), (root / 'key.pem').read_bytes(),
                trust=(root / 'ca.pem').read_bytes() if (root / 'ca.pem').exists() else b'')
        else:
            chain, key = self.acme_certificate(profile)
            import_certificate(profile['hostname'], chain, key)
        with installation_lock(installation_directory(self.config['stack']) / 'identity'):
            document = json.loads(self.settings.read_text())
            old = document.get('ingress')
            ops.verify_installation_engine(ops.Docker(self.config), self.config, self.settings)
            if old:
                self.save('previous', old)
            try:
                self.deploy_profile(document, profile, reconcile=not old or old['hostname'] != profile['hostname'])
            except Exception:
                logger.exception('HTTPS activation failed; attempting restoration when available')
                if old:
                    try:
                        self.deploy_profile(document, old, reconcile=True)
                    except Exception:
                        logger.exception('HTTPS rollback also failed; restoration could not be verified')
                        raise ValueError('HTTPS activation and recovery failed. Use CLI recover; HTTP was not re-enabled.') from None
                    raise ValueError('HTTPS activation failed. The previous HTTPS configuration was restored.') from None
                raise
            self.save('job', {'state': 'active', 'message': 'HTTPS is active. Open the Console at https://' + profile['hostname'], 'revision': profile['revision']})
        return self.status()

    def deploy_profile(self, document, profile, reconcile):
        from scripts.deployment import docker_operations as ops
        document = copy.deepcopy(document)
        self.activate_files(profile)
        document['ingress'] = profile
        document['insecure_local_development'] = False
        document['settings'].update(public_urls(profile))
        document['settings']['OAUTH2_PROXY_COOKIE_SECURE'] = 'true'
        document['settings']['OAUTH2_PROXY_WHITELIST_DOMAINS'] = profile['hostname']
        ops.write_json(self.settings, document)
        self.config = ops.load_configuration(self.settings)
        docker = ops.Docker(self.config)
        stack, _, assets = ops.render(self.config)
        names = [n for n in ('keycloak', 'console', 'oauth2-proxy', 'signoz-authz', 'signoz', 'litellm',
                             'rokorag', 'mcp-direct', 'native-configuration-worker', 'traefik') if n in stack['services']]
        live = docker.services([self.config['stack'] + '_' + name for name in names])
        for name in names:
            existing = live.get(self.config['stack'] + '_' + name)
            if not existing:
                raise ValueError('Deploy the application before applying HTTPS. Missing service: ' + name)
            stack['services'][name]['image'] = existing['Spec']['TaskTemplate']['ContainerSpec']['Image']
        ops.provision_resources(docker, self.config, stack, assets)
        ops.deploy_subset(docker, self.config, stack, names, 300)
        ops.save_state(ops.state_path(self.settings), self.config)
        if reconcile:
            self.reconcile_identity(docker)
        self.verify(profile)

    def reconcile_identity(self, docker):
        # Run fixed code in a short-lived host maintenance container; Console
        # holds no Keycloak administrator credential.
        ids = docker.run('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + self.config['stack'] + '_console').split()
        if len(ids) != 1:
            raise ValueError('Console is not ready for identity callback reconciliation.')
        from scripts.deployment.identity_maintenance import call
        try:
            output = json.dumps(call(docker, self.config, 'ingress'))
        except ValueError as error:
            # The maintenance job reports only a fixed stage, never provider output.
            stage = getattr(error, 'stage', None)
            output = json.dumps({'status': 'error', 'stage': stage} if isinstance(stage, str) else {})
        try:
            result = json.loads(output)
        except (ValueError, TypeError):
            result = {}
        if isinstance(result, dict) and result.get('status') in {'ok', 'skipped'}:
            return
        messages = {
            'credentials': 'Console credentials could not be loaded. Check its mounted secrets and secret-loading entrypoint.',
            'identity_state': 'Could not read identity setup state. Check Console database connectivity and migrations.',
            'client_configuration': 'Could not update sign-in client URLs. Check Keycloak availability and its administrator credentials.',
            'discovery': 'Could not read public sign-in discovery from the Console. Check hostname resolution, HTTPS routing and CA trust inside the container.',
            'issuer': 'Public sign-in discovery returned an unexpected issuer. Check the Keycloak public URL and gateway route.',
        }
        stage = result.get('stage') if isinstance(result, dict) else None
        fallback = 'The Console verification process did not return a valid result. Check its secret-loading entrypoint and installed verification module.'
        detail = messages.get(stage, fallback) if isinstance(stage, str) else fallback
        raise ValueError('HTTPS sign-in verification failed: ' + detail + ' Correct the problem and rerun setup; pending verification is retained.')

    def operation(self, action, payload=None):
        if action == 'status':
            return self.status()
        if not self.lock.acquire(blocking=False):
            raise ValueError('Another HTTPS operation is in progress.')
        try:
            if action == 'login-origin':
                raise ValueError('Sign-in addresses are now connection-specific. Redeploy this release, then check sign-in in Chat clients. No shared login-origin setting is used.')
            if action == 'configure':
                with self.maintenance_lock():
                    return self.configure(payload or {})
            if action == 'validate':
                with self.maintenance_lock():
                    return self.validate_pending()
            if action in {'apply', 'recover'}:
                return self.apply(action == 'recover')
            raise ValueError('Unknown HTTPS operation.')
        except Exception as error:
            message = str(error) if isinstance(error, ValueError) else 'HTTPS operation failed. Inspect host service diagnostics and use CLI recovery if needed.'
            self.save('job', {'state': 'failed', 'message': message})
            raise ValueError(message) from None
        finally:
            self.lock.release()

    def maintenance_lock(self):
        from shared.native_enrollment import installation_lock
        from scripts.deployment.installation_paths import installation_directory
        return installation_lock(installation_directory(self.config['stack']) / 'identity')
