"""Check development registry configuration and trust using Docker doubles and temporary files."""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from tests.test_release_bundle import builder
import local_registry
from scripts.deployment.registry_trust import install_trust, trust_bundle_registry

CERT = '-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----\n'


class LocalRegistryTests(unittest.TestCase):
    def docker(self, existing=None):
        def call(*args, **kwargs):
            if args[:2] == ('container', 'ls'):
                return local_registry.NAME if existing else ''
            if args[:2] == ('container', 'inspect'):
                if existing is None:
                    raise subprocess.CalledProcessError(1, args)
                return json.dumps([existing])
            if 'route' in args:
                return '1.1.1.1 via 172.20.0.1 dev eth0 src 172.20.0.2'
            if 'registry-certificate' in args:
                return CERT.rstrip()
            return ''
        return Mock(side_effect=call)

    def test_automatic_registry_address_trust_and_persistent_storage(self):
        """
        GIVEN the local registry case configured with docker.
        WHEN local_registry.start_registry() runs.
        THEN prefix equals '172.20.0.2:5001/rokorag-dev' and registry['certificate']
          equals CERT.
        """
        docker = self.docker()
        prefix, registry = local_registry.start_registry(docker, {})
        self.assertEqual(prefix, '172.20.0.2:5001/rokorag-dev')
        self.assertEqual(registry['certificate'], CERT)
        commands = [call.args for call in docker.call_args_list]
        self.assertTrue(any(local_registry.NAME + '-data:/var/lib/registry' in cmd for cmd in commands))
        self.assertTrue(any('registry-ready' in cmd for cmd in commands))
        self.assertEqual(docker.run.call_args.kwargs['input'], CERT)

    def test_existing_registry_reused_and_foreign_container_preserved(self):
        """
        GIVEN the local registry case configured with existing and docker.
        WHEN local_registry.start_registry() runs.
        THEN docker receives the expected call and any() is false.
        """
        existing = {'Config': {'Labels': {local_registry.LABEL: 'true',
                    local_registry.LABEL + '.endpoint': 'registry.test:5002'}}}
        docker = self.docker(existing)
        local_registry.start_registry(docker, {'localRegistry': {'host': 'registry.test', 'port': 5002}})
        docker.assert_any_call('container', 'start', local_registry.NAME)
        self.assertFalse(any(call.args[:2] == ('container', 'rm') for call in docker.call_args_list))
        docker = self.docker({'Config': {'Labels': {}}})
        with self.assertRaisesRegex(ValueError, 'not managed'):
            local_registry.start_registry(docker, {'localRegistry': {'host': 'registry.test'}})
        self.assertFalse(any(call.args[:2] == ('container', 'rm') for call in docker.call_args_list))

    def test_windows_loopback_registry_keeps_the_legacy_endpoint(self):
        """GIVEN a Windows test build, WHEN its registry starts,
        THEN push and pull share a loopback-only listener and both names are covered by TLS.
        """
        docker = self.docker()
        prefix, registry = local_registry.start_registry(docker, {'localRegistry': {'windowsWslLoopback': True}})
        self.assertEqual(prefix, '127.0.0.1:5002/rokorag-dev')
        self.assertEqual(registry, {'endpoint': 'host.wslc.internal:5002', 'certificate': CERT})
        commands = [call.args for call in docker.call_args_list]
        self.assertTrue(any('IP:127.0.0.1,DNS:host.wslc.internal' in cmd for cmd in commands))
        self.assertTrue(any('127.0.0.1:5002:5000' in cmd for cmd in commands))
        self.assertTrue(any(local_registry.NAME + '-windows-data:/var/lib/registry' in cmd for cmd in commands))
        self.assertFalse(any(local_registry.NAME in cmd for cmd in commands))
        self.assertEqual(docker.run.call_args.args[-1], '127.0.0.1:5002')

    def test_changed_address_recreates_container_but_retains_data(self):
        """
        GIVEN the local registry case configured with docker.
        WHEN local_registry.start_registry() runs.
        THEN changed address recreates container but retains data.
        """
        docker = self.docker({'Config': {'Labels': {local_registry.LABEL: 'true',
                             local_registry.LABEL + '.endpoint': '172.20.0.3:5001'}}})
        local_registry.start_registry(docker, {})
        docker.assert_any_call('container', 'rm', '-f', local_registry.NAME)
        self.assertFalse(any(call.args[:2] == ('volume', 'rm') for call in docker.call_args_list))

    def test_invalid_options_fail_before_mutation(self):
        """
        GIVEN the local registry fixtures used by this case.
        WHEN self.docker() runs.
        THEN ValueError is raised and any() is false.
        """
        for options in ({'port': 0}, {'port': '5001'}, {'host': 'bad/host'}, {'host': '../trust'}):
            docker = self.docker()
            with self.subTest(options=options), self.assertRaises(ValueError):
                local_registry.start_registry(docker, {'localRegistry': options})
            self.assertFalse(any(call.args[:2] == ('volume', 'create') for call in docker.call_args_list))

    def test_bundle_trust_checksums_and_no_external_registry_mutation(self):
        """
        GIVEN the local registry case configured with docker.
        WHEN trust_bundle_registry() runs.
        THEN docker.run receives no calls and docker.run.call_args.kwargs['input']
          equals CERT.
        """
        docker = Mock()
        trust_bundle_registry('.', docker, {})
        docker.run.assert_not_called()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'development-registry.crt'
            path.write_text(CERT, encoding='ascii')
            manifest = {'developmentRegistry': {'endpoint': '172.20.0.2:5001', 'certificate': path.name},
                        'files': {path.name: hashlib.sha256(path.read_bytes()).hexdigest()}}
            trust_bundle_registry(directory, docker, manifest)
            self.assertEqual(docker.run.call_args.kwargs['input'], CERT)
            path.write_text('tampered')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                trust_bundle_registry(directory, docker, manifest)

    def test_explicit_registry_startup_does_not_start_local_registry(self):
        """
        GIVEN the local registry fixtures used by this case.
        WHEN builder.main() runs.
        THEN explicit registry startup does not start local registry.
        """
        with patch.object(builder, 'configuration', return_value={'imageRepositoryPrefix': 'docker.io/team'}), \
             patch.object(builder, 'start_registry') as start, \
             patch('sys.argv', ['build_release.py', '--registry-only']):
            builder.main()
        start.assert_not_called()

    def test_trust_rejects_invalid_endpoint(self):
        """
        GIVEN the local registry fixtures used by this case.
        WHEN install_trust() runs.
        THEN trust rejects invalid endpoint.
        """
        with self.assertRaises(ValueError):
            install_trust(Mock(), '../../trust', CERT)
