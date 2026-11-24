# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from unittest.mock import patch
from io import BytesIO
from urllib.error import HTTPError

from app.dataservices.bifrost_model_service import BifrostModelService, BifrostCredentialError
from app.services.embedding_service import EmbeddingService


class EmbeddingRunMetadataTests(unittest.TestCase):
    def test_indexing_errors_use_provider_model_not_old_display_name(self):
        """
        GIVEN the embedding run metadata case configured with client.
        WHEN client.get_model() runs.
        THEN model.model_name equals 'openai/text-embedding-3-large' and
          client._request.call_args.args[2]['model'] equals 'deployment'.
        """
        client = BifrostModelService()
        client._request = Mock(return_value={'data': [{'model_name': 'old-display-name',
            'model_info': {'id': 'deployment', 'mode': 'embedding'},
            'bifrost_params': {'model': 'openai/text-embedding-3-large'}}]})
        model = client.get_model('deployment')
        self.assertEqual(model.model_name, 'openai/text-embedding-3-large')
        client._request.return_value = {'data': []}
        with self.assertRaisesRegex(RuntimeError, 'openai/text-embedding-3-large'):
            client.embed(model, 'text')
        self.assertEqual(client._request.call_args.args[2]['model'], 'deployment')

    def test_credential_failure_is_distinguished_from_generic_provider_failure(self):
        """
        GIVEN the embedding run metadata case configured with client.
        WHEN client._request() runs.
        THEN credential failure is distinguished from generic provider failure.
        """
        client = BifrostModelService()
        for headers in ({'X-ROKORAG-Failure': 'credential_unavailable'}, {}):
            error = HTTPError('http://bifrost', 503, 'Unavailable', headers,
                              BytesIO(b'{"error":{"message":"ROKORAG_CREDENTIAL_UNAVAILABLE: Native timed out"}}'))
            with patch('app.dataservices.bifrost_model_service.urlopen', side_effect=error):
                with self.assertRaises(BifrostCredentialError):
                    client._request('POST', '/embeddings', {})

    def test_embedding_run_reaches_bifrost_request_without_credentials(self):
        """
        GIVEN the embedding run metadata case configured with client and run.
        WHEN service.embed_cloud() runs.
        THEN service.embed_cloud() equals [0.1, 0.2] and
          client._request.call_args.args[2] equals the expected value.
        """
        client = BifrostModelService()
        client._request = Mock(return_value={'data': [{'index': 0, 'embedding': [.1, .2]}]})
        client.get_model = Mock(return_value=SimpleNamespace(is_active=True, mode='embedding', model_name='openai/text-embedding-3-small', model_id='deployment'))
        service = EmbeddingService(bifrost_model_service=client)
        run = {'job_id': 'fixture-job', 'run_number': 2}
        self.assertEqual(service.embed_cloud('text', 'deployment', 2, sync_run=run), [.1, .2])
        self.assertEqual(client._request.call_args.args[2], {
            'model': 'deployment', 'input': ['text'], 'metadata': {'rokorag_sync_run': run}})
