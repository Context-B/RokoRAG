import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from shared import docling_models as models
from shared.docling_images import CPU, GPU
from scripts.deployment import docker_operations as ops
from scripts.deployment.release_artifacts import catalog
from scripts.deployment.resource_plan import resolve
from tests.test_swarm_deploy import configuration


class ModelCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.content = b'verified model weights'
        self.spec = {'revision': 'reviewed-revision', 'files': [{
            'path': 'model.bin', 'bytes': len(self.content),
            'sha256': hashlib.sha256(self.content).hexdigest(),
            'url': 'https://models.example/model.bin'}]}
        self.patch = patch.object(models, 'specification', return_value=self.spec)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        # The downloader runs on Linux; emulate only flock on the Windows test runner.
        if sys.platform == 'win32':
            p = patch.dict(sys.modules, {'fcntl': Mock()})
            p.start()
            self.addCleanup(p.stop)

    def response(self, body, status=200, headers=None):
        response = io.BytesIO(body)
        response.status = status
        response.headers = headers or {}
        response.geturl = lambda: 'https://models.example/model.bin'
        return response

    def test_verified_publication_reuses_cache_and_survives_revision_change(self):
        """
        GIVEN the Docling resources case configured with fetch.
        WHEN models.prepare() runs.
        THEN fetch.call_count equals 1 and models.status('code-formula',
          self.root)['state'] equals 'ready'.
        """
        fetch = Mock(side_effect=lambda *a, **k: self.response(self.content))
        models.prepare('code-formula', self.root, opener=fetch)
        models.prepare('code-formula', self.root, opener=fetch)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(models.status('code-formula', self.root)['state'], 'ready')
        original = models.location('code-formula', self.root)
        self.spec['revision'] = 'next-revision'
        self.assertNotEqual(models.status('code-formula', self.root)['state'], 'ready')
        models.prepare('code-formula', self.root, opener=fetch)
        self.assertTrue(original.is_dir())

    def test_cached_revision_repairs_reader_permissions_without_download(self):
        """
        GIVEN the Docling resources case configured with destination and fetch.
        WHEN models.prepare() runs.
        THEN fetch receives no calls and modes[path] equals 493.
        """
        models.prepare('code-formula', self.root, opener=lambda *a, **k: self.response(self.content))
        destination = models.location('code-formula', self.root)
        fetch = Mock(side_effect=AssertionError('must reuse downloaded model'))
        modes = {}
        with patch.object(Path, 'chmod', autospec=True,
                          side_effect=lambda path, mode: modes.update({path: mode})):
            models.prepare('code-formula', self.root, opener=fetch)
        fetch.assert_not_called()
        for path in (self.root, destination.parent, destination):
            self.assertEqual(modes[path], 0o755)
        for name in ('ready.json', 'model.bin'):
            self.assertEqual(modes[destination / name], 0o644)

    def test_bad_checksum_is_not_published_and_can_retry(self):
        """
        GIVEN the Docling resources fixtures used by this case.
        WHEN models.status() runs.
        THEN bad checksum is not published and can retry.
        """
        with self.assertRaisesRegex(ValueError, 'checksum'):
            models.prepare('code-formula', self.root, opener=lambda *a, **k: self.response(b'x' * len(self.content)))
        self.assertFalse(models.location('code-formula', self.root).exists())
        self.assertEqual(models.status('code-formula', self.root)['state'], 'failed')
        models.prepare('code-formula', self.root, opener=lambda *a, **k: self.response(self.content))
        self.assertEqual(models.status('code-formula', self.root)['state'], 'ready')

    def test_stale_ready_record_cannot_hide_a_missing_file(self):
        """
        GIVEN the Docling resources case configured with fetch.
        WHEN models.status() runs.
        THEN stale ready record cannot hide a missing file.
        """
        fetch = lambda *a, **k: self.response(self.content)
        models.prepare('code-formula', self.root, opener=fetch)
        (models.location('code-formula', self.root) / 'model.bin').unlink()
        self.assertEqual(models.status('code-formula', self.root)['state'], 'failed')
        models.prepare('code-formula', self.root, opener=fetch)
        self.assertEqual(models.status('code-formula', self.root)['state'], 'ready')

    def test_partial_range_and_server_ignoring_range(self):
        """
        GIVEN the Docling resources fixtures used by this case.
        WHEN models.location('code-formula', root).with_name() runs.
        THEN request.headers['Range'] equals 'bytes=5-' and read_bytes() equals
          self.content.
        """
        for resumed in (True, False):
            with self.subTest(resumed=resumed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                stage = models.location('code-formula', root).with_name('reviewed-revision.partial')
                stage.mkdir(parents=True)
                (stage / 'model.bin').write_bytes(self.content[:5])
                def fetch(request, **kwargs):
                    self.assertEqual(request.headers['Range'], 'bytes=5-')
                    return self.response(self.content[5:] if resumed else self.content,
                                         206 if resumed else 200,
                                         {'Content-Range': f'bytes 5-{len(self.content)-1}/{len(self.content)}'})
                models.prepare('code-formula', root, opener=fetch)
                self.assertEqual((models.location('code-formula', root) / 'model.bin').read_bytes(), self.content)

    def test_disk_full_and_unknown_model(self):
        """
        GIVEN the Docling resources fixtures used by this case.
        WHEN models.specification() runs.
        THEN fetch receives no calls and KeyError is raised.
        """
        with patch.object(models.shutil, 'disk_usage', return_value=Mock(free=0)):
            fetch = Mock()
            with self.assertRaisesRegex(OSError, 'Insufficient'):
                models.prepare('code-formula', self.root, opener=fetch)
            fetch.assert_not_called()
        self.patch.stop()
        with self.assertRaises(KeyError):
            models.specification('../../unreviewed')


class ResourceSelectionTests(unittest.TestCase):
    def test_audio_disabled_is_explicit_and_enabled_uses_separate_service(self):
        """
        GIVEN the Docling resources fixtures used by this case.
        WHEN DoclingApiClient._service_url() runs.
        THEN audio disabled is explicit and enabled uses separate service.
        """
        from app.dataservices.docling_api_client import DoclingApiClient, ParserBusy
        with patch.dict('os.environ', {'ROKORAG_AUDIO_ENABLED': 'false'}):
            with self.assertRaisesRegex(ValueError, 'Audio transcription is disabled'):
                DoclingApiClient._service_url('audio')
        with patch('app.dataservices.docling_api_client.audio_enabled', return_value=True), \
                patch.dict('os.environ', {'ROKORAG_AUDIO_URL': 'http://audio:5001'}):
            self.assertEqual(DoclingApiClient._service_url('audio'), 'http://audio:5001')
        with patch('shared.docling_models.status', return_value={'state': 'downloading'}):
            with self.assertRaisesRegex(ParserBusy, 'downloading'):
                DoclingApiClient._require_models({'code': True, 'formula': False})
            DoclingApiClient._require_models({'code': False, 'formula': False})

    def test_cpu_gpu_audio_and_independent_embedding_matrix(self):
        """
        GIVEN the Docling resources case configured with recipes.
        WHEN ops.render() runs.
        THEN stack['services']['docling']['image'] equals GPU if gpu else CPU and
          'docling' is absent from builds.
        """
        recipes = catalog(ops.ROOT)
        for gpu in (False, True):
            for audio in (False, True):
                for embedding in (False, True):
                    with self.subTest(gpu=gpu, audio=audio, embedding=embedding):
                        config = configuration()
                        device = 'GPU-12345678-1234-1234-1234-123456789012'
                        config['settings'].update(DOCLING_GPU_UUID=device if gpu else '',
                            FASTEMBED_GPU_UUID=device if embedding else '',
                            DOCLING_AUDIO_ENABLED=str(audio).lower())
                        stack, builds, assets = ops.render(config)
                        self.assertEqual(stack['services']['docling']['image'], GPU if gpu else CPU)
                        self.assertNotIn('docling', builds)
                        self.assertEqual('docling-audio' in stack['services'], audio)
                        self.assertEqual(stack['services']['console']['environment']['ROKORAG_AUDIO_ENABLED'],
                                         str(audio).lower())
                        self.assertEqual(builds['fastembed']['args']['FASTEMBED_EXTRA'],
                            'fastembed-gpu-service' if embedding else 'fastembed-service')
                        if audio:
                            self.assertEqual(builds['docling-audio']['args']['DOCLING_BASE_IMAGE'], GPU if gpu else CPU)
                        plan = resolve(ops.ROOT, None, config, stack)
                        pulls = {service: image['reference'] for image in plan['images'] for service in image['services']}
                        self.assertEqual(pulls['docling'], GPU if gpu else CPU)
                        self.assertEqual('docling-audio' in pulls, audio)
                        self.assertEqual('whisper-tiny' in {model['id'] for model in plan['models']}, audio)
                        worker = stack['services']['docling-model-worker']
                        self.assertNotIn('ROKORAG_NATIVE_ROLE_FILE', worker['environment'])
                        self.assertFalse(any(m['target'] == '/var/run/docker.sock' for m in worker['volumes']))
        self.assertEqual(set(recipes['docling']), {'cpu', 'gpu'})
        self.assertIsNone(recipes['docling']['cpu']['build'])

    def test_plan_deduplicates_replicas_and_filters_disabled_services(self):
        """
        GIVEN the Docling resources fixtures used by this case.
        WHEN ops.render() runs.
        THEN [m['id'] for m in plan['models']] equals ['rapidocr-latin'] and
          'docling-audio' is absent from names.
        """
        config = configuration()
        config['settings']['DOCLING_AUDIO_ENABLED'] = 'false'
        stack, _, _ = ops.render(config)
        engine = Mock()
        engine.inspect.return_value = None
        plan = resolve(ops.ROOT, engine, config, stack)
        self.assertEqual([m['id'] for m in plan['models']], ['rapidocr-latin'])
        names = {n for image in plan['images'] for n in image['services']}
        self.assertNotIn('docling-audio', names)
        self.assertNotIn('clickhouse', names)
        self.assertNotIn('mcp', names)
        before = copy.deepcopy(plan)
        stack['services']['docling']['deploy']['replicas'] = 20
        self.assertEqual(resolve(ops.ROOT, engine, config, stack), before)


if __name__ == '__main__':
    unittest.main()
