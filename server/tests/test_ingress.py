import base64
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import patch, Mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.ingress import validate, public_urls
from scripts.deployment.ingress_certificates import import_certificate
from scripts.deployment import ingress_render
from scripts.deployment import docker_operations as ops
from tests.test_swarm_deploy import configuration


def profile(mode='manual', challenge='http'):
    return dict(version=1, hostname='rokorag.example.com', mode=mode, challenge=challenge,
                email='admin@example.com', revision='a' * 32, staging=False)


def certificates():
    now = dt.datetime.now(dt.timezone.utc)
    root_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Test enterprise CA')])
    root = (x509.CertificateBuilder().subject_name(root_name).issuer_name(root_name)
            .public_key(root_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()), critical=False)
            .sign(root_key, hashes.SHA256()))
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'rokorag.example.com')]))
            .issuer_name(root_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=60))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName('rokorag.example.com')]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, None, None), critical=True)
            .sign(root_key, hashes.SHA256()))
    pem = lambda c: c.public_bytes(serialization.Encoding.PEM)
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return leaf, key, root, pem(leaf), private, pem(root)


class IngressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.leaf, cls.key, cls.ca, cls.chain, cls.private, cls.trust = certificates()

    def test_manual_pem_and_pfx_validate_private_ca(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN import_certificate() runs.
        THEN b'PRIVATE KEY' appears in key and info['days_remaining'] is greater than
          50.
        """
        chain, key, info = import_certificate('rokorag.example.com', self.chain, self.private, trust=self.trust)
        self.assertIn(b'PRIVATE KEY', key)
        self.assertGreater(info['days_remaining'], 50)
        pfx = pkcs12.serialize_key_and_certificates(b'test', self.key, self.leaf, [self.ca], serialization.BestAvailableEncryption(b'password'))
        self.assertEqual(import_certificate('rokorag.example.com', pfx, password=b'password', trust=self.trust, pfx=True)[1], key)
        for host, password, trust in [('wrong.example.com', b'password', self.trust), ('rokorag.example.com', b'wrong', self.trust), ('rokorag.example.com', b'password', b'')]:
            with self.subTest(host=host, password=password, trust=bool(trust)), self.assertRaises(ValueError):
                import_certificate(host, pfx, password=password, trust=trust, pfx=True)

    def test_manual_rejects_mismatch_and_untrusted_chain(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN certificates() runs.
        THEN manual rejects mismatch and untrusted chain.
        """
        other = certificates()[4]
        for key, trust in [(other, self.trust), (self.private, b'')]:
            with self.assertRaises(ValueError):
                import_certificate('rokorag.example.com', self.chain, key, trust=trust)

    def test_configuration_rejects_injected_host_and_unknown_fields(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN validate() runs.
        THEN configuration rejects injected host and unknown fields.
        """
        for host in ['host:443', 'https://example.com', 'example.com/path', 'example.com` || true']:
            with self.subTest(host=host), self.assertRaises(ValueError):
                validate(dict(profile(), hostname=host))
        with self.assertRaises(ValueError):
            validate(dict(profile(), private_key='secret'))
        self.assertEqual(public_urls(profile())['KEYCLOAK_PUBLIC_URL'], 'https://rokorag.example.com/identity')

    def render(self, mode='manual', challenge='http', monitoring=True):
        config = configuration()
        config['observability'] = monitoring
        config['settings']['TRAEFIK_DASHBOARD_ENABLED'] = 'true'
        config['ingress'] = profile(mode, challenge)
        with tempfile.TemporaryDirectory() as tmp, patch.object(ingress_render, 'directory', return_value=Path(tmp)):
            return ops.render(config)[0]

    def test_manual_routes_share_443_and_preserve_authentication(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN self.render() runs.
        THEN [p['published'] for p in edge['ports']] equals [443] and any() is false.
        """
        stack = self.render()
        edge = stack['services']['traefik']
        self.assertEqual([p['published'] for p in edge['ports']], [443])
        self.assertFalse(any('redirect' in c for c in edge['command']))
        for name in ('console', 'keycloak', 'oauth2-proxy', 'signoz', 'litellm'):
            self.assertNotIn('ports', stack['services'][name])
        console = stack['services']['console']
        self.assertEqual(console['environment']['KEYCLOAK_PUBLIC_URL'], 'https://rokorag.example.com/identity')
        self.assertIn('https-management@file', console['deploy']['labels']['traefik.http.routers.console-ui.middlewares'])
        self.assertEqual(stack['services']['keycloak']['deploy']['labels']['traefik.http.routers.identity.middlewares'],
                         'identity-prefix@file,identity-origin@file,rokorag-navigation@file')
        signoz = stack['services']['signoz']
        self.assertEqual(signoz['environment']['SIGNOZ_GLOBAL_EXTERNAL__URL'], 'https://rokorag.example.com/logs/')
        self.assertIn('rokorag-signoz-oidc@swarm', signoz['deploy']['labels']['traefik.http.routers.signoz-ui.middlewares'])
        self.assertIn('logs-slash@file', signoz['deploy']['labels']['traefik.http.routers.signoz-ui.middlewares'])
        self.assertIn('PathPrefix(`/logs/`)', signoz['deploy']['labels']['traefik.http.routers.signoz-ui.rule'])
        self.assertIn('--api.basepath=/gateway', edge['command'])

    def test_acme_http_and_dns_publish_only_required_ports(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN self.render() runs.
        THEN [p['published'] for p in edge['ports']] equals ports and the expected value
          equals 'websecure'.
        """
        for challenge, ports in [('http', [443, 80]), ('cloudflare', [443])]:
            stack = self.render('acme', challenge)
            edge = stack['services']['traefik']
            self.assertEqual([p['published'] for p in edge['ports']], ports)
            labels = edge['deploy']['labels']
            self.assertEqual(labels['traefik.http.routers.traefik-dashboard.entrypoints'], 'websecure')
            self.assertNotIn('CF_DNS_API_TOKEN', edge['environment'])
            if challenge == 'cloudflare':
                self.assertEqual(edge['environment']['CF_DNS_API_TOKEN_FILE'], '/run/rokorag-dns/token')

    def test_staging_cannot_activate_and_disabled_services_stay_disabled(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN self.render() runs.
        THEN staging cannot activate and disabled services stay disabled.
        """
        config = configuration()
        config['ingress'] = dict(profile('acme'), staging=True)
        with self.assertRaises(ValueError):
            ops.render(config)
        self.assertNotIn('signoz', self.render(monitoring=False)['services'])

    def test_dynamic_config_uses_strict_tls_and_versioned_keys(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN ingress_render.dynamic() runs.
        THEN dynamic config uses strict TLS and versioned keys.
        """
        value = json.loads(ingress_render.dynamic(profile(), 'proof'))
        self.assertTrue(value['tls']['options']['rokorag']['sniStrict'])
        self.assertIn('a' * 32, value['tls']['certificates'][0]['keyFile'])

    def test_logs_redirect_only_normalizes_the_base_path(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN ingress_render.dynamic() runs.
        THEN redirect['replacement'] equals 'https://${1}/logs/${2}' and match is
          present.
        """
        import re
        redirect = json.loads(ingress_render.dynamic(profile()))['http']['middlewares']['logs-slash']['redirectRegex']
        self.assertEqual(redirect['replacement'], 'https://${1}/logs/${2}')
        for source in ('https://rokorag.example.com/logs', 'https://192.168.13.8/logs?view=recent'):
            match = re.fullmatch(redirect['regex'], source)
            self.assertIsNotNone(match)
            self.assertEqual('https://' + match[1] + '/logs/' + (match[2] or ''), source.replace('/logs', '/logs/', 1))
        for path in ('/logs/', '/logs/assets/app.js', '/logs/api/v1/query', '/logs-other', '/'):
            self.assertIsNone(re.fullmatch(redirect['regex'], 'https://rokorag.example.com' + path))

    def test_console_requires_admin_and_transport_proof(self):
        """
        GIVEN the ingress case configured with app and client.
        WHEN the client sends GET /admin/https.
        THEN console requires admin and transport proof.
        """
        from console.ingress import router
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)
        self.assertEqual(client.get('/admin/https').status_code, 403)
        app = FastAPI()
        app.include_router(router)
        @app.middleware('http')
        async def principal(request, next):
            request.state.principal = Mock(is_pipeline_administrator=True)
            return await next(request)
        client = TestClient(app)
        with patch('console.ingress.Path.read_text', return_value='private-proof'), patch('console.ingress.call', return_value={}) as call:
            self.assertEqual(client.post('/admin/https', data={'action': 'configure'}, headers={'x-forwarded-proto': 'https'}).status_code, 403)
            call.assert_not_called()
            response = client.get('/admin/https', headers={'x-rokorag-https-bootstrap': 'private-proof'})
            self.assertEqual(response.status_code, 200)
            self.assertIn('HTTPS and certificates', response.text)
            response = client.post('/admin/https', data={'action': 'apply'}, headers={'x-rokorag-https-bootstrap': 'private-proof'})
            self.assertIn('Confirm the address change', response.text)

    def test_manager_stages_no_private_material_in_status(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN Manager() runs.
        THEN 'PRIVATE KEY' is absent from json.dumps() and payload['key'] is absent from
          json.dumps().
        """
        from scripts.deployment.ingress_manager import Manager
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            config = configuration()
            path.write_text(json.dumps(config))
            with patch.object(ops, 'load_configuration', return_value=config), patch('scripts.deployment.ingress_manager.directory', return_value=Path(tmp) / 'ingress'):
                manager = Manager(path)
                payload = dict(profile=profile(), certificate=base64.b64encode(self.chain).decode(), key=base64.b64encode(self.private).decode(), trust=base64.b64encode(self.trust).decode())
                state = manager.configure(payload)
                self.assertNotIn('PRIVATE KEY', json.dumps(state))
                self.assertNotIn(payload['key'], json.dumps(state))
                self.assertEqual(state['job']['state'], 'configured')
                with self.assertRaises(ValueError):
                    manager.apply()
                with patch('socket.getaddrinfo', return_value=[]):
                    state = manager.validate_pending()
                self.assertEqual(state['job']['state'], 'validated')

    def test_failed_https_replacement_restores_previous_revision(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN nullcontext() runs.
        THEN failed HTTPS replacement restores previous revision.
        """
        from scripts.deployment.ingress_manager import Manager
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            config = configuration()
            old = profile()
            config['ingress'] = old
            path.write_text(json.dumps(config))
            with patch.object(ops, 'load_configuration', return_value=config), patch('scripts.deployment.ingress_manager.directory', return_value=Path(tmp) / 'ingress'):
                manager = Manager(path)
                payload = dict(profile=profile(), certificate=base64.b64encode(self.chain).decode(), key=base64.b64encode(self.private).decode(), trust=base64.b64encode(self.trust).decode())
                manager.configure(payload)
                pending = manager.document('pending')
                manager.save('validated', pending)
                with patch('shared.native_enrollment.installation_lock', return_value=nullcontext()), patch.object(ops, 'verify_installation_engine'), patch.object(manager, 'deploy_profile', side_effect=[ValueError('failed'), None]) as deploy:
                    with self.assertRaisesRegex(ValueError, 'previous HTTPS configuration was restored'):
                        manager.apply()
                self.assertEqual(deploy.call_args_list[0].args[1], pending)
                self.assertEqual(deploy.call_args_list[1].args[1], old)

    def test_first_activation_failure_does_not_restore_http(self):
        """
        GIVEN the ingress fixtures used by this case.
        WHEN nullcontext() runs.
        THEN first activation failure does not restore HTTP.
        """
        from scripts.deployment.ingress_manager import Manager
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            config = configuration()
            path.write_text(json.dumps(config))
            with patch.object(ops, 'load_configuration', return_value=config), patch('scripts.deployment.ingress_manager.directory', return_value=Path(tmp) / 'ingress'):
                manager = Manager(path)
                manager.configure(dict(profile=profile(), certificate=base64.b64encode(self.chain).decode(), key=base64.b64encode(self.private).decode(), trust=base64.b64encode(self.trust).decode()))
                manager.save('validated', manager.document('pending'))
                with patch('shared.native_enrollment.installation_lock', return_value=nullcontext()), patch.object(ops, 'verify_installation_engine'), patch.object(manager, 'deploy_profile', side_effect=ValueError('failed')) as deploy:
                    with self.assertRaisesRegex(ValueError, 'failed'):
                        manager.apply()
                self.assertEqual(deploy.call_count, 1)

    def test_legacy_config_unchanged_and_https_survives_setup(self):
        """
        GIVEN the ingress case configured with before.
        WHEN ops.render() runs.
        THEN config['settings'] equals before and 'CONSOLE_PUBLIC_URL' is absent from
          json.loads(path.read_text())['settings'].
        """
        from scripts.setup.public_urls import configure
        config = configuration()
        before = dict(config['settings'])
        ops.render(config)
        self.assertEqual(config['settings'], before)
        config['ingress'] = profile()
        config['insecure_local_development'] = False
        ops.validate_config(config)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            path.write_text(json.dumps(config))
            configure(path)
            self.assertNotIn('CONSOLE_PUBLIC_URL', json.loads(path.read_text())['settings'])
            from shared.public_urls import settings_for
            self.assertEqual(settings_for(json.loads(path.read_text()))['CONSOLE_PUBLIC_URL'], 'https://rokorag.example.com')
            with self.assertRaisesRegex(ValueError, 'HTTPS and certificates'):
                configure(path, host='different.example.com')


if __name__ == '__main__':
    unittest.main()
