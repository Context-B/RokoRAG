# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import unittest
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import Mock, patch

from jinja2 import Environment, FileSystemLoader
from console.services.litellm_model_service import LiteLlmModelService, LiteLlmModelError


class ModelInventoryTests(unittest.TestCase):
    def setUp(self):
        self.service = LiteLlmModelService.__new__(LiteLlmModelService)
        self.service.store = Mock()
        self.service.store.deployments.return_value = []
        self.service.store.query.return_value = []
        self.remote = {'model_name': 'duplicate-name', 'model_info': {'id': 'obsolete-id', 'mode': 'embedding'},
                       'litellm_params': {'model': 'openai/embedding'}}
        self.service._request = Mock(return_value={'data': [self.remote]})

    def test_remote_only_model_is_visible_and_deletable_but_not_assignable(self):
        model, = self.service.list_models()
        self.assertTrue(model.obsolete)
        self.assertFalse(model.is_active)
        template = Environment(loader=FileSystemLoader(Path(__file__).parents[1]/'console/templates'))
        html = template.get_template('admin/partials/model_list.html').render(models=[model], used_model_ids=set(), error='')
        self.assertIn('/obsolete-id/delete', html)
        self.assertIn('Obsolete Bifrost record', html)
        self.assertNotIn('/obsolete-id/edit', html)
        self.assertNotIn('/obsolete-id/retry', html)
        self.assertEqual(model.model_name, 'embedding')
        self.assertNotIn('duplicate-name', html)

    def test_registered_model_uses_provider_identifier_in_all_console_views(self):
        from shared.model_sources import ModelSource
        self.service.store.source.return_value = ModelSource('connection', 'openai', 'https://api.openai.com/v1')
        model = self.service._view({'id': 'deployment', 'source_id': 'connection',
            'model_name': 'old-display-name', 'provider_model_name': 'text-embedding-3-large',
            'is_active': True, 'sync_state': 'applied'})
        self.assertEqual(model.model_name, 'text-embedding-3-large')
        self.assertEqual(model.source_name, 'OpenAI - https://api.openai.com/v1')

    def test_inventory_failure_is_not_silently_hidden(self):
        self.service._request.side_effect = LiteLlmModelError('offline')
        with self.assertRaisesRegex(LiteLlmModelError, 'cannot be verified.*offline'):
            self.service.list_models()

    def test_synchronization_failure_preserves_litellm_detail(self):
        from shared.model_sources import ModelSource
        row = {'id': 'deployment', 'source_id': 'connection', 'model_name': 'name',
               'provider_model_name': 'provider-model', 'is_active': True, 'revision': 3}
        self.service.store.deployment.return_value = row
        self.service.store.source.return_value = ModelSource(
            'connection', 'openai', 'https://api.openai.com/v1'
        )
        self.service._request.side_effect = LiteLlmModelError('provider rejected the model')
        with self.assertRaisesRegex(LiteLlmModelError, 'provider rejected the model') as raised:
            self.service.synchronize('deployment')
        self.assertIsInstance(raised.exception.__cause__, LiteLlmModelError)
        self.service.store.mark.assert_called_once_with('deployment', 'failed', 3)

    def test_http_error_detail_is_bounded_and_master_key_is_redacted(self):
        self.service.base_url = 'http://litellm:4000'
        self.service.timeout_seconds = 10
        self.service.master_key = 'private-master-key'
        self.service._request = LiteLlmModelService._request.__get__(self.service)
        body = b'{"error":{"message":"provider failed with private-master-key"}}'
        error = HTTPError('http://litellm/model', 400, 'Bad Request', {}, BytesIO(body))
        with patch('console.services.litellm_model_service.urlopen', side_effect=error), \
                self.assertRaises(LiteLlmModelError) as raised:
            self.service._request('GET', '/model')
        self.assertIn('provider failed with [redacted]', str(raised.exception))
        self.assertNotIn('private-master-key', str(raised.exception))
        self.assertIs(raised.exception.__cause__, error)

    def test_delete_only_changes_authoritative_registry(self):
        self.service.delete_model('obsolete-id')
        self.service._request.assert_not_called()
        self.assertIn('DELETE FROM ai.model_deployments', self.service.store.query.call_args.args[0])

    def test_referenced_model_delete_retains_registry(self):
        self.service.store.query.return_value = [{'exists': 1}]
        with self.assertRaisesRegex(LiteLlmModelError, 'different embedding model'):
            self.service.delete_model('obsolete-id')
        self.assertFalse(any('DELETE' in call.args[0] for call in self.service.store.query.call_args_list))
