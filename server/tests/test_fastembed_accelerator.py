"""Check FastEmbed device selection and readiness through FastEmbedAcceleratorTests.

Tests simulate inference and write model markers in temporary directories.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import os
import importlib.util
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastembed_service.accelerator import use_cuda
if importlib.util.find_spec('fastembed'):
    from fastembed_service.model_manager import ModelInferenceError, ModelManager
    from shared.fastembed_cache import model_ready_marker


@unittest.skipUnless(importlib.util.find_spec('fastembed'), 'FastEmbed service extra required')
class FastEmbedAcceleratorTests(unittest.TestCase):
    def setUp(self):
        prepared = Mock()
        prepared.inputs.side_effect = lambda texts, query=False: texts
        preparation = patch.object(ModelManager, 'preparation', return_value=prepared)
        preparation.start()
        self.addCleanup(preparation.stop)
        resolver = patch('fastembed_service.preparation.resolve')
        resolver.start()
        self.addCleanup(resolver.stop)

    def tearDown(self):
        use_cuda.cache_clear()
        ModelManager._load_model.cache_clear()

    def test_cpu_selection_and_invalid_device(self):
        """
        GIVEN the FastEmbed accelerator fixtures used by this case.
        WHEN use_cuda() runs.
        THEN use_cuda() is false.
        """
        use_cuda.cache_clear()
        with patch.dict(os.environ, FASTEMBED_DEVICE='cpu'):
            self.assertFalse(use_cuda())
        use_cuda.cache_clear()
        with patch.dict(os.environ, FASTEMBED_DEVICE='invalid'):
            with self.assertRaisesRegex(ValueError, 'cpu or cuda'):
                use_cuda()

    def test_device_choice_applies_to_download_and_inference(self):
        """
        GIVEN the FastEmbed accelerator fixtures used by this case.
        WHEN manager.download_model() runs.
        THEN both devices report verification in order and publish a ready model.
        """
        for cuda in (False, True):
            with self.subTest(cuda=cuda), tempfile.TemporaryDirectory() as directory, \
                    patch('fastembed_service.model_manager.use_cuda', return_value=cuda), \
                    patch('fastembed_service.model_manager.TextEmbedding') as model:
                manager = ModelManager(directory)
                manager.get_model = Mock(return_value=Mock(dimensions=3))
                model.return_value.embed.return_value = [[1, 2, 3]]
                steps = []
                manager.download_model('test', progress=steps.append)
                self.assertEqual(steps, ['metadata', 'embedding', 'dimensions', 'saving'])
                self.assertTrue(model_ready_marker(manager.cache_root, 'test').is_file())
                self.assertIs(model.call_args.kwargs['cuda'], cuda)
                manager._load_model('test')
                self.assertIs(model.call_args.kwargs['cuda'], cuda)

    def test_failed_cuda_check_prevents_manager_startup(self):
        """
        GIVEN the FastEmbed accelerator fixtures used by this case.
        WHEN the test evaluates the prepared state.
        THEN failed cuda check prevents manager startup.
        """
        with patch('fastembed_service.model_manager.use_cuda', side_effect=RuntimeError('CUDA failed')):
            with self.assertRaisesRegex(RuntimeError, 'CUDA failed'):
                ModelManager('/unused')

    def test_download_failure_preserves_and_logs_original_error(self):
        """
        GIVEN the FastEmbed accelerator fixtures used by this case.
        WHEN manager.download_model() runs.
        THEN download failure preserves and logs original error.
        """
        with tempfile.TemporaryDirectory() as directory, \
                patch('fastembed_service.model_manager.use_cuda', return_value=False), \
                patch('fastembed_service.model_manager.TextEmbedding',
                      side_effect=RuntimeError('model cache is read-only')):
            manager = ModelManager(directory)
            manager.get_model = Mock(return_value=Mock(dimensions=3))
            with self.assertLogs('fastembed_service.model_manager', level='ERROR') as logs, \
                    self.assertRaisesRegex(Exception, 'RuntimeError: model cache is read-only') as raised:
                manager.download_model('test')
        self.assertIsInstance(raised.exception.__cause__, RuntimeError)
        self.assertIn('model cache is read-only', '\n'.join(logs.output))

    def test_search_uses_query_embedding_without_changing_document_embedding(self):
        """
        GIVEN the FastEmbed accelerator fixtures used by this case.
        WHEN manager.embed() runs.
        THEN search uses query embedding without changing document embedding.
        """
        with tempfile.TemporaryDirectory() as directory, \
                patch('fastembed_service.model_manager.use_cuda', return_value=False):
            manager = ModelManager(directory)
            manager.get_model = Mock(return_value=Mock(downloaded=True, dimensions=3))
            loaded = Mock()
            loaded.embed.side_effect = [[[1, 0, 0]], [[0, 1, 0]]]
            with patch.object(manager, '_load_model', return_value=loaded):
                self.assertEqual(manager.embed('test', ['question'], 3, query=True), [[1, 0, 0]])
                loaded.embed.assert_called_once_with(['question'])
                self.assertEqual(manager.embed('test', ['document'], 3), [[0, 1, 0]])
            loaded.query_embed.assert_not_called()
            self.assertEqual([call.args for call in loaded.embed.call_args_list], [(['question'],), (['document'],)])

    def test_inference_failure_reloads_model_and_retries_once(self):
        """
        GIVEN the FastEmbed accelerator fixtures used by this case.
        WHEN manager.embed() runs.
        THEN inference failure reloads model and retries once.
        """
        with tempfile.TemporaryDirectory() as directory, \
                patch('fastembed_service.model_manager.use_cuda', return_value=False):
            manager = ModelManager(directory)
            manager.get_model = Mock(return_value=Mock(downloaded=True, dimensions=3))
            failed, recovered = Mock(), Mock()
            failed.embed.side_effect = RuntimeError('CUDA session unavailable')
            recovered.embed.return_value = [[1, 2, 3]]
            with patch.object(manager, '_load_model', side_effect=[failed, recovered]) as load, \
                    self.assertLogs('fastembed_service.model_manager', level='WARNING') as logs:
                self.assertEqual(manager.embed('test', ['document'], 3), [[1, 2, 3]])
            load.cache_clear.assert_called_once_with()
            self.assertIn('CUDA session unavailable', '\n'.join(logs.output))

    def test_repeated_inference_failure_preserves_both_causes(self):
        """
        GIVEN the FastEmbed accelerator fixtures used by this case.
        WHEN str() runs.
        THEN repeated inference failure preserves both causes.
        """
        with tempfile.TemporaryDirectory() as directory, \
                patch('fastembed_service.model_manager.use_cuda', return_value=False):
            manager = ModelManager(directory)
            manager.get_model = Mock(return_value=Mock(downloaded=True, dimensions=3))
            first, second = Mock(), Mock()
            first.embed.side_effect = RuntimeError('CUDA out of memory')
            second.embed.side_effect = ValueError('CUDA session is invalid')
            with patch.object(manager, '_load_model', side_effect=[first, second]), \
                    patch('fastembed_service.model_manager.logger.warning'), \
                    self.assertRaises(ModelInferenceError) as raised:
                manager.embed('test', ['document'], 3)
            self.assertIn('ValueError: CUDA session is invalid', str(raised.exception))
            self.assertIn('RuntimeError: CUDA out of memory', str(raised.exception))
            self.assertIsInstance(raised.exception.__cause__, ValueError)

    def test_unrecoverable_inference_marks_service_unhealthy_and_retryable(self):
        """
        GIVEN the FastEmbed accelerator case configured with request.
        WHEN main.EmbeddingContext() runs.
        THEN unrecoverable inference marks service unhealthy and retryable.
        """
        from fastapi import HTTPException
        from fastembed_service import main

        request = main.EmbedRequest(
            model_name='test',
            texts=['document'],
            dimensions=3,
            context=main.EmbeddingContext(
                embedding_request_id='request-1',
                generation_id='generation-1',
                file_path='/data/document.pdf',
                chunk_index=0,
            ),
        )
        failure = ModelInferenceError('RuntimeError: CUDA session is invalid')
        try:
            with patch.object(main.model_manager, 'embed', side_effect=failure), \
                    patch.object(main, 'log_embedding'):
                with self.assertRaises(HTTPException) as raised:
                    main.embed(request)
            self.assertEqual(raised.exception.status_code, 503)
            self.assertEqual(raised.exception.headers['X-ROKORAG-Embedding-Recovering'], '1')
            with self.assertRaises(HTTPException) as unhealthy:
                main.health()
            self.assertEqual(unhealthy.exception.status_code, 503)
            self.assertIn('CUDA session is invalid', unhealthy.exception.detail)
        finally:
            main.runtime_failure = None
