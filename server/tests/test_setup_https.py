from contextlib import ExitStack, redirect_stdout
import datetime as dt
import io
import json
from pathlib import Path, PurePosixPath
import tempfile
import unittest
from unittest.mock import patch, Mock

from cryptography import x509
from scripts.setup.https import prepare
from scripts.deployment.ingress_certificates import generate_certificate, import_certificate
from scripts.deployment.ingress_manager import Manager
from scripts.deployment import docker_operations as ops
from shared.ingress import validate, public_urls
from tests.test_swarm_deploy import configuration


class SetupHttpsTests(unittest.TestCase):
    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.root = Path(self.context.enter_context(tempfile.TemporaryDirectory()))
        self.path = self.root / 'settings.json'
        self.config = configuration()
        self.path.write_text(json.dumps(self.config))
        self.context.enter_context(patch.object(ops, 'load_configuration', side_effect=lambda *a, **k: json.loads(self.path.read_text())))
        self.context.enter_context(patch('scripts.deployment.ingress_manager.directory', return_value=self.root / 'ingress'))
        self.context.enter_context(patch('scripts.deployment.ingress_render.directory', return_value=self.root / 'ingress'))
        self.context.enter_context(patch('socket.getaddrinfo', return_value=[]))
        self.output = self.context.enter_context(redirect_stdout(io.StringIO()))

    def run_setup(self, answers, **kwargs):
        iterator = iter(answers)
        prompt = Mock(side_effect=lambda _: next(iterator))
        prepare(self.path, prompt=prompt, **kwargs)
        return prompt

    def test_generated_first_setup_and_no_changes_preserve_keys(self):
        """
        GIVEN the setup HTTPS case configured with saved and manager.
        WHEN ops.render() runs.
        THEN saved['ingress']['validity_days'] equals 120 and 'CONSOLE_PUBLIC_URL' is
          absent from saved['settings'].
        """
        self.run_setup(['ubrr', '3', '120'])
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved['ingress']['validity_days'], 120)
        self.assertNotIn('CONSOLE_PUBLIC_URL', saved['settings'])
        from shared.public_urls import settings_for
        self.assertEqual(settings_for(saved)['CONSOLE_PUBLIC_URL'], 'https://ubrr')
        self.assertFalse(saved['insecure_local_development'])
        manager = Manager(self.path)
        revision = saved['ingress']['revision']
        key = manager.root / 'certificates' / revision / 'key.pem'
        before = key.read_bytes()
        prompt = self.run_setup([''])
        prompt.assert_called_once_with('Change HTTPS/SSL settings? [y/N]: ')
        self.assertEqual(key.read_bytes(), before)
        self.assertEqual(json.loads(self.path.read_text()), saved)
        self.assertFalse((key.parent / 'ca-key.pem').exists())
        self.assertTrue((manager.root / 'local-ca' / revision / 'key.pem').exists())
        stack = ops.render(saved)[0]
        for name in ('console', 'keycloak', 'rokorag', 'oauth2-proxy', 'bifrost'):
            self.assertNotIn('ports', stack['services'][name])
        self.assertEqual([p['published'] for p in stack['services']['traefik']['ports']], [443])

    def test_ca_reused_and_replacement_requires_confirmation(self):
        """
        GIVEN the setup HTTPS case configured with ca and original.
        WHEN self.run_setup() runs.
        THEN ca reused and replacement requires confirmation.
        """
        self.run_setup(['ubrr', '3', '30'])
        ca = self.root / 'ingress/local-ca.pem'
        original = ca.read_bytes()
        self.run_setup(['y', '', '3', '60'])
        self.assertEqual(ca.read_bytes(), original)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'cancelled'):
            self.run_setup(['y', '', '3', '1000', 'n'])
        self.assertEqual(self.path.read_bytes(), before)
        self.run_setup(['y', '', '3', '1000', 'y'])
        self.assertNotEqual(ca.read_bytes(), original)

    def test_cancel_certificate_menu_preserves_saved_configuration_and_keys(self):
        """
        GIVEN the setup HTTPS case configured with before and files.
        WHEN self.run_setup() runs.
        THEN cancel certificate menu preserves saved configuration and keys.
        """
        self.run_setup(['ubrr', '3', '30'])
        before = self.path.read_bytes()
        files = {p: p.read_bytes() for p in (self.root / 'ingress').rglob('*') if p.is_file()}
        for cancel in ('c', 'C'):
            with patch.object(Manager, 'configure') as configure, patch.object(Manager, 'validate_pending') as validate_pending:
                self.run_setup(['y', 'other-host', cancel], secret=Mock(side_effect=AssertionError('Must not request credentials')))
                configure.assert_not_called()
                validate_pending.assert_not_called()
            self.assertEqual(before, self.path.read_bytes())
            self.assertEqual(files, {p: p.read_bytes() for p in (self.root / 'ingress').rglob('*') if p.is_file()})
        self.assertIn('C) Cancel', self.output.getvalue())

    def test_cancel_requires_valid_saved_certificate_and_is_not_first_setup_option(self):
        """
        GIVEN the setup HTTPS fixtures used by this case.
        WHEN self.output.getvalue() runs.
        THEN cancel requires valid saved certificate and is not first setup option.
        """
        self.run_setup(['ubrr', 'c', '3', '30'])
        self.assertNotIn('C) Cancel', self.output.getvalue())
        revision = json.loads(self.path.read_text())['ingress']['revision']
        (self.root / 'ingress/certificates' / revision / 'key.pem').unlink()
        with self.assertRaisesRegex(ValueError, 'needs repair'):
            self.run_setup(['y', '', 'c'])

    def test_unattended_missing_or_broken_certificate_stops(self):
        """
        GIVEN the setup HTTPS case configured with revision.
        WHEN prepare() runs.
        THEN unattended missing or broken certificate stops.
        """
        with self.assertRaisesRegex(ValueError, 'interactively'):
            prepare(self.path, unattended=True)
        self.run_setup(['ubrr', '3', ''])
        prepare(self.path, unattended=True)
        revision = json.loads(self.path.read_text())['ingress']['revision']
        (self.root / 'ingress/certificates' / revision / 'key.pem').unlink()
        with self.assertRaisesRegex(ValueError, 'needs repair'):
            prepare(self.path, unattended=True)

    def test_failed_validation_preserves_existing_configuration(self):
        """
        GIVEN the setup HTTPS fixtures used by this case.
        WHEN self.run_setup() runs.
        THEN failed validation preserves existing configuration.
        """
        self.run_setup(['ubrr', '3', ''])
        before = self.path.read_bytes()
        tls_before = (self.root / 'ingress/dynamic/tls.yml').read_bytes()
        with patch.object(Manager, 'validate_pending', side_effect=ValueError('DNS failure')):
            with self.assertRaisesRegex(ValueError, 'DNS failure'):
                self.run_setup(['y', 'other', '3', ''])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual((self.root / 'ingress/dynamic/tls.yml').read_bytes(), tls_before)

    def test_manual_and_acme_choices(self):
        """
        GIVEN the setup HTTPS fixtures used by this case.
        WHEN self.path.read_text() runs.
        THEN json.loads(self.path.read_text())['ingress']['mode'] equals 'manual' and
          provision receives the expected call.
        """
        chain, key, ca, _ = generate_certificate('server.example.com', 30)
        for name, data in [('chain', chain), ('key', key), ('ca', ca)]:
            (self.root / name).write_bytes(data)
        self.run_setup(['server.example.com', '2', '', str(self.root / 'chain'), str(self.root / 'key'), str(self.root / 'ca')], secret=lambda _: '')
        self.assertEqual(json.loads(self.path.read_text())['ingress']['mode'], 'manual')
        with patch.object(Manager, 'provision_acme') as provision:
            self.run_setup(['y', '', '1', 'admin@example.com', '2'], secret=lambda _: 'dns-secret')
        provision.assert_called_once()
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved['ingress']['challenge'], 'cloudflare')
        self.assertNotIn('dns-secret', self.path.read_text())
        self.assertNotIn('dns-secret', self.output.getvalue())

    def test_generated_dns_ip_lifetimes_and_trust(self):
        """
        GIVEN the setup HTTPS fixtures used by this case.
        WHEN validate() runs.
        THEN remaining.days equals 13 and
          x509.load_pem_x509_certificate(ca).not_valid_after_utc is greater than
          leaf.not_valid_after_utc.
        """
        for host in ('ubrr', '192.168.13.151', '::1'):
            chain, key, ca, _ = generate_certificate(host, 14)
            import_certificate(host, chain, key, trust=ca)
            leaf = x509.load_pem_x509_certificate(chain)
            remaining = leaf.not_valid_after_utc - dt.datetime.now(dt.timezone.utc)
            self.assertEqual(remaining.days, 13)
            self.assertGreater(x509.load_pem_x509_certificate(ca).not_valid_after_utc, leaf.not_valid_after_utc)
        self.assertEqual(public_urls(dict(version=1, hostname='::1', mode='generated'))['CONSOLE_PUBLIC_URL'], 'https://[::1]')
        for days in (0, -1, 1.5, True, 36501):
            with self.assertRaises(ValueError):
                validate(dict(version=1, hostname='ubrr', mode='generated', validity_days=days))
        with self.assertRaisesRegex(ValueError, 'fully qualified'):
            validate(dict(version=1, hostname='ubrr', mode='acme'))

    def test_certificate_failure_prevents_deployment_workflow(self):
        """
        GIVEN the setup HTTPS case configured with operations and flow.
        WHEN flow.run() runs.
        THEN certificate failure prevents deployment workflow.
        """
        from contextlib import nullcontext
        from scripts.deployment.deploy_workflow import DeploymentWorkflow
        from scripts.deployment.requests import DeploymentRequest
        operations = Mock()
        operations.read_settings.return_value = self.config
        flow = DeploymentWorkflow(DeploymentRequest('setup', self.path, yes=True), operations)
        with patch('os.name', 'posix'), patch('os.geteuid', return_value=0, create=True), \
             patch('scripts.deployment.installation_paths.installation_directory', return_value=PurePosixPath('/test')), \
             patch('shared.native_enrollment.installation_lock', return_value=nullcontext()), \
             patch('scripts.setup.https.prepare', side_effect=ValueError('certificate failed')):
            with self.assertRaisesRegex(ValueError, 'certificate failed'):
                flow.run()
        operations.Docker.assert_not_called()
        operations.deploy_subset.assert_not_called()

    def test_expired_certificates_are_rejected(self):
        """
        GIVEN the setup HTTPS case configured with actual datetime and clock.
        WHEN generate_certificate() runs.
        THEN expired certificates are rejected.
        """
        actual_datetime = dt.datetime
        class Yesterday(actual_datetime):
            @classmethod
            def now(cls, tz=None):
                return actual_datetime.now(tz) - dt.timedelta(days=3)
        from types import SimpleNamespace
        clock = SimpleNamespace(datetime=Yesterday, timedelta=dt.timedelta, timezone=dt.timezone)
        with patch('scripts.deployment.ingress_certificates.datetime', clock):
            chain, key, ca, _ = generate_certificate('ubrr', 1)
        with self.assertRaisesRegex(ValueError, 'Certificate validation failed'):
            import_certificate('ubrr', chain, key, trust=ca)
