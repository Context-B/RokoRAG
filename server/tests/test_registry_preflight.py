import base64
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'build/scripts'))
import registry_preflight as registry


class RegistryPreflightTests(unittest.TestCase):
    def test_request_retries_network_failure_then_succeeds(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN registry.request() runs.
        THEN request retries network failure then succeeds.
        """
        response = MagicMock()
        response.__enter__.return_value = SimpleNamespace(status=202, headers={}, read=lambda: b'ok')
        with patch.object(registry, 'build_opener') as opener, patch.object(registry.time, 'sleep') as sleep:
            opener.return_value.open.side_effect = [URLError('secret-detail'), response]
            result = registry.request('https://ghcr.io/v2/test/blobs/uploads/', 'Bearer secret', 'POST')
        self.assertEqual(result, (202, {}, b'ok'))
        sleep.assert_called_once_with(2)

    def test_request_network_retries_are_bounded_and_hide_secrets(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN registry.request() runs.
        THEN request network retries are bounded and hide secrets.
        """
        with patch.object(registry, 'build_opener') as opener, patch.object(registry.time, 'sleep') as sleep, \
             patch('builtins.print') as output:
            opener.return_value.open.side_effect = TimeoutError('secret-detail')
            with self.assertRaisesRegex(RuntimeError, 'after 4 attempts') as error:
                registry.request('https://ghcr.io/token?secret-query', 'Basic secret-auth')
            self.assertEqual(opener.return_value.open.call_count, 4)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4, 8])
        self.assertNotIn('secret', str(error.exception) + str(output.call_args_list))

    def test_request_retries_only_transient_http_errors(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN registry.request() runs.
        THEN request retries only transient HTTP errors.
        """
        for status, attempts in [(408, 4), (429, 4), (500, 4), (502, 4), (503, 4), (504, 4),
                                 (401, 1), (403, 1), (404, 1), (405, 1)]:
            with self.subTest(status=status), patch.object(registry, 'build_opener') as opener, \
                 patch.object(registry.time, 'sleep'):
                opener.return_value.open.side_effect = HTTPError('https://ghcr.io/token', status, 'secret', {}, None)
                with self.assertRaises(registry.RegistryHTTPError) as error:
                    registry.request('https://ghcr.io/token', 'Basic secret')
                self.assertEqual(error.exception.status, status)
                self.assertEqual(opener.return_value.open.call_count, attempts)

    def test_interactive_login_passes_hidden_pat_only_over_stdin(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN registry.credentials() runs.
        THEN registry.credentials() equals 'Basic saved' and 'test-pat' is absent from '
          '.join().
        """
        with patch.object(registry, 'saved_credentials', side_effect=[RuntimeError('missing'), 'Basic saved']), \
             patch.object(registry.sys.stdin, 'isatty', return_value=True), \
             patch('builtins.input', return_value='user'), \
             patch.object(registry.getpass, 'getpass', return_value='test-pat'), \
             patch.object(registry.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(registry.credentials(interactive=True), 'Basic saved')
            self.assertNotIn('test-pat', ' '.join(run.call_args.args[0]))
            self.assertEqual(run.call_args.kwargs['input'], 'test-pat\n')

    def test_noninteractive_login_does_not_prompt(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN registry.credentials() runs.
        THEN noninteractive login does not prompt.
        """
        with patch.object(registry, 'saved_credentials', side_effect=RuntimeError('missing')), \
             patch.object(registry.sys.stdin, 'isatty', return_value=False), patch('builtins.input') as prompt:
            with self.assertRaisesRegex(RuntimeError, 'missing'):
                registry.credentials(interactive=True)
            prompt.assert_not_called()

    def test_saved_login_does_not_prompt(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN registry.credentials() runs.
        THEN saved login does not prompt.
        """
        with patch.object(registry, 'saved_credentials', return_value='Basic saved'), patch('builtins.input') as prompt:
            self.assertEqual(registry.credentials(interactive=True), 'Basic saved')
            prompt.assert_not_called()

    def test_http_failure_does_not_disclose_token_or_response_body(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN registry.request() runs.
        THEN HTTP failure does not disclose token or response body.
        """
        with patch.object(registry, 'build_opener') as opener:
            opener.return_value.open.side_effect = HTTPError(
                'https://ghcr.io/token', 403, 'secret-content', {}, None)
            with self.assertRaises(RuntimeError) as error:
                registry.request('https://ghcr.io/token', 'Basic secret-credential')
        self.assertIn('HTTP 403', str(error.exception))
        self.assertNotIn('secret', str(error.exception))

    def test_missing_credentials_fail_with_login_instruction(self):
        """
        GIVEN registry preflight with login instruction.
        WHEN registry.credentials() runs.
        THEN the assertions verify missing credentials fail with login instruction.
        """
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'DOCKER_CONFIG': directory}):
            with self.assertRaisesRegex(RuntimeError, 'docker login ghcr.io'):
                registry.credentials()

    def test_push_check_starts_and_cancels_empty_upload(self):
        """
        GIVEN the registry preflight case configured with location and responses.
        WHEN registry.check_push() runs.
        THEN push check starts and cancels empty upload.
        """
        location = '/v2/context-b/rokorag-test/blobs/uploads/id?state=opaque'
        responses = [(200, {}, b'{"token":"test-token"}'),
                     (202, {'Location': location}, b''), (204, {}, b'')]
        with patch.object(registry, 'request', side_effect=responses) as request:
            registry.check_push('context-b/rokorag-test', 'Basic test')
        self.assertIn('pull%2Cpush', request.call_args_list[0].args[0])
        self.assertEqual(request.call_args_list[1].args[2], 'POST')
        self.assertEqual(request.call_args_list[2].args,
                         ('https://ghcr.io' + location, 'Bearer test-token', 'DELETE'))

    def test_denied_upload_identifies_package(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN str() runs.
        THEN RuntimeError is raised and 'ghcr.io/context-b/rokorag-test' appears in
          str().
        """
        with patch.object(registry, 'request', side_effect=[(200, {}, b'{"token":"secret"}'),
                                                          RuntimeError('HTTP 403')]):
            with self.assertRaises(RuntimeError) as error:
                registry.check_push('context-b/rokorag-test', 'Basic private')
        self.assertIn('ghcr.io/context-b/rokorag-test', str(error.exception))
        self.assertNotIn('secret', str(error.exception))
        self.assertNotIn('private', str(error.exception))

    def test_ghcr_singular_upload_path_and_unsupported_cancellation(self):
        """
        GIVEN the registry preflight case configured with responses.
        WHEN registry.check_push() runs.
        THEN request.call_args.args[2] equals 'DELETE'.
        """
        responses = [(200, {}, b'{"token":"test-token"}'),
                     (202, {'Location': '/v2/context-b/rokorag-test/blobs/upload/id'}, b''),
                     registry.RegistryHTTPError('DELETE', 405)]
        with patch.object(registry, 'request', side_effect=responses) as request:
            registry.check_push('context-b/rokorag-test', 'Basic test')
        self.assertEqual(request.call_args.args[2], 'DELETE')

    def test_upload_location_cannot_send_credentials_to_other_host(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN registry.check_push() runs.
        THEN upload location cannot send credentials to other host.
        """
        with patch.object(registry, 'request', side_effect=[(200, {}, b'{"token":"secret"}'),
                (202, {'Location': 'https://example.com/upload'}, b'')]) as request:
            with self.assertRaisesRegex(RuntimeError, 'unexpected upload cancellation URL'):
                registry.check_push('context-b/rokorag-test', 'Basic private')
        self.assertEqual(request.call_count, 2)

    def test_credentials_use_configured_helper_without_exposing_output_on_failure(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN registry.credentials() runs.
        THEN RuntimeError is raised and 'secret' is absent from str().
        """
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'config.json').write_text(json.dumps({'credsStore': 'desktop'}))
            with patch.dict(os.environ, {'DOCKER_CONFIG': directory}), \
                 patch.object(registry.subprocess, 'run', return_value=SimpleNamespace(
                     returncode=1, stdout='secret', stderr='secret')):
                with self.assertRaises(RuntimeError) as error:
                    registry.credentials()
            self.assertNotIn('secret', str(error.exception))
            self.assertIn('docker login', str(error.exception))

    def test_inline_credentials_and_registry_specific_helper(self):
        """
        GIVEN the registry preflight fixtures used by this case.
        WHEN registry.credentials() runs.
        THEN registry.credentials() equals 'Basic ' + auth and run.call_args.args[0]
          equals ['docker-credential-specific', 'get'].
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            auth = base64.b64encode(b'user:pat').decode()
            path.write_text(json.dumps({'auths': {'ghcr.io': {'auth': auth}}}))
            with patch.dict(os.environ, {'DOCKER_CONFIG': directory}):
                self.assertEqual(registry.credentials(), 'Basic ' + auth)
                path.write_text(json.dumps({'credsStore': 'default', 'credHelpers': {'ghcr.io': 'specific'}}))
                with patch.object(registry.subprocess, 'run', return_value=SimpleNamespace(
                        returncode=0, stdout='{"Username":"user","Secret":"pat"}')) as run:
                    self.assertEqual(registry.credentials(), 'Basic ' + auth)
                    self.assertEqual(run.call_args.args[0], ['docker-credential-specific', 'get'])
