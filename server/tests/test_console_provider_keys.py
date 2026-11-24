# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from starlette.datastructures import FormData
from starlette.requests import Request
from console import model_sources
from shared.model_sources import ModelSource, ModelSourceError
from shared.provider_credentials import ProviderCredentialError
from shared.audit_context import AuditContext


class ConsoleProviderKeyTests(unittest.IsolatedAsyncioTestCase):
    def request(self):
        request = Request({'type':'http', 'method':'GET', 'path':'/admin/ai/sources', 'headers':[]})
        request.state.audit_context = self.audit_context
        return request

    def test_list_shows_add_provider_without_inline_form(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.request() runs.
        THEN list shows add provider without inline form.
        """
        body = model_sources.sources(self.request()).body.decode()
        self.assertIn('Add Provider', body)
        self.assertIn(self.source.endpoint, body)
        self.assertNotIn('<form', body)
        self.assertNotIn('<dialog', body)

    def test_used_provider_shows_count_and_disables_remove(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.request() runs.
        THEN used provider shows count and disables remove.
        """
        self.store.usage_counts.return_value = {self.source.id: 2}
        body = model_sources.sources(self.request()).body.decode()
        self.assertIn('In use by 2 models', body)
        self.assertIn('disabled title="In use by 2 model(s)"', body)
        self.assertIn('>Remove</button>', body)

    async def test_duplicate_local_name_is_rejected_before_key_storage(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.submit() runs.
        THEN duplicate local name is rejected before key storage.
        """
        self.store.list_sources.return_value = [ModelSource(str(uuid4()), 'local', 'http://server:8000', local_name='Workstation')]
        body = await self.submit(provider='local', local_name='workstation')
        self.assertIn('already exists', body)
        self.client.store.assert_not_called()

    async def test_local_name_is_saved_and_shown_in_modal(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.request() runs.
        THEN local name is saved and shown in modal.
        """
        await self.submit(provider='local', local_name='Workstation', credential_id='', api_key='')
        self.assertEqual(self.store.save.call_args.args[0].local_name, 'Workstation')
        self.store.source.return_value = self.store.save.call_args.args[0]
        body = model_sources.edit(self.request(), self.store.source.return_value.id).body.decode()
        self.assertIn('value="Workstation"', body)
        self.assertIn('name="local_name"', body)

    def test_new_and_edit_open_modal(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.request() runs.
        THEN '<dialog' appears in body and title appears in body.
        """
        self.store.source.return_value = self.source
        for response, title in [(model_sources.new(self.request()), 'Add AI provider'),
                                (model_sources.edit(self.request(), self.source.id), 'Edit AI provider')]:
            body = response.body.decode()
            self.assertIn('<dialog', body)
            self.assertIn(title, body)
            self.assertIn('showModal()', body)
            self.assertIn('name="api_key"', body)
            self.assertNotIn('name="name"', body)
            self.assertIn('>Cancel</button>', body)

    def test_connection_test_targets_deployment_id(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN model_sources.action() runs.
        THEN connection test targets deployment ID.
        """
        for mode in ('embedding', 'chat'):
            model = SimpleNamespace(source_id=self.source.id, is_active=True, sync_state='applied',
                                    mode=mode, model_id='selected-deployment', model_name='shared-name')
            service = Mock()
            service.list_models.return_value = [model]
            with patch.object(model_sources.BifrostModelService, 'from_environment', return_value=service), \
                 patch.object(model_sources, 'page'):
                model_sources.action(Mock(), self.source.id, 'test')
            self.assertEqual(service._request.call_args.args[2]['model'], 'selected-deployment')

    def setUp(self):
        self.audit_context = AuditContext('https://identity.test', 'admin-1', 'admin', str(uuid4()), str(uuid4()))
        audit_patch = patch('shared.audit_operations.record', new_callable=AsyncMock)
        audit_patch.start()
        self.addCleanup(audit_patch.stop)
        self.credential_id = str(uuid4())
        self.source = ModelSource(str(uuid4()), 'openai', 'https://provider.test/v1', credential_id=self.credential_id)
        self.store = Mock()
        self.store.credential_update.side_effect = lambda *args: nullcontext()
        self.store.list_sources.return_value = [self.source]
        self.store.usage_counts.return_value = {}
        self.client = Mock()
        self.client.call.return_value = SimpleNamespace(available=True)
        self.store_patch = patch.object(model_sources, 'ModelSourceStore', return_value=self.store)
        self.client_patch = patch.object(model_sources, 'ProviderCredentialClient', return_value=self.client)
        self.store_patch.start(); self.client_patch.start()
        self.addCleanup(self.store_patch.stop); self.addCleanup(self.client_patch.stop)

    async def submit(self, **values):
        request = Request({'type':'http', 'method':'POST', 'path':'/admin/ai/sources', 'headers':[]})
        request.state.audit_context = self.audit_context
        request.form = AsyncMock(return_value=FormData({
            'provider':'openai', 'endpoint':'https://provider.test/v1',
            'credential_id':'new', 'api_key':'fixture-secret-key', **values}))
        response = await model_sources.save(request)
        body = response.body.decode()
        self.assertNotIn('fixture-secret-key', body)
        self.assertNotIn('rokorag-native:', body)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        return body

    async def test_new_key_is_forwarded_but_never_persisted_in_source(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.submit() runs.
        THEN new key is forwarded but never persisted in source.
        """
        body = await self.submit()
        self.assertIn('API key stored securely', body)
        saved = self.store.save.call_args.args[0]
        self.client.store.assert_called_once_with(saved.credential_id, saved.endpoint, 'fixture-secret-key')
        self.assertNotIn('fixture-secret-key', repr(saved))
        self.assertNotIn('<dialog', body)

    async def test_existing_key_is_used_without_resolving_secret(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.submit() runs.
        THEN existing key is used without resolving secret.
        """
        await self.submit(credential_id=self.credential_id, api_key='')
        self.client.store.assert_not_called()
        self.client.call.assert_called_once_with('Status', self.credential_id, self.source.endpoint)

    async def test_pasted_provider_key_is_trimmed_before_storage(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.submit() runs.
        THEN pasted provider key is trimmed before storage.
        """
        await self.submit(api_key=' \tfixture-secret-key\r\n\u00a0')
        self.assertEqual(self.client.store.call_args.args[2], 'fixture-secret-key')

    async def test_replace_shared_key_reports_affected_sources(self):
        """
        GIVEN the console provider keys case configured with other.
        WHEN self.submit() runs.
        THEN replace shared key reports affected sources.
        """
        other = ModelSource(str(uuid4()), 'openai', self.source.endpoint, credential_id=self.credential_id)
        self.store.list_sources.return_value = [self.source, other]
        body = await self.submit(id=self.source.id, credential_id=self.credential_id)
        self.assertIn('1 other source(s)', body)
        self.client.store.assert_called_once_with(self.credential_id, self.source.endpoint, 'fixture-secret-key')

    async def test_changed_destination_requires_key_on_page(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.submit() runs.
        THEN changed destination requires key on page.
        """
        body = await self.submit(id=self.source.id, credential_id=self.credential_id,
                                api_key='', endpoint='https://other.test/v1')
        self.assertIn('Enter the API key to authorize the changed endpoint', body)
        self.store.save.assert_not_called(); self.client.store.assert_not_called()

    async def test_native_unavailable_does_not_update_source(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.submit() runs.
        THEN native unavailable does not update source.
        """
        self.client.store.side_effect = ProviderCredentialError('fixture-secret-key')
        body = await self.submit()
        self.assertIn('did not confirm', body)
        self.store.save.assert_not_called()

    async def test_database_failure_reports_partial_success_without_key(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.submit() runs.
        THEN database failure reports partial success without key.
        """
        self.store.save.side_effect = ModelSourceError('fixture-secret-key')
        body = await self.submit()
        self.assertIn('API key was stored, but source settings could not be saved', body)

    async def test_validate_metadata_before_storing(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.submit() runs.
        THEN 'supported provider' appears in body and self.client.store receives no
          calls.
        """
        body = await self.submit(provider='unsupported')
        self.assertIn('supported provider', body)
        self.client.store.assert_not_called()

    async def test_local_without_key_needs_no_native_connection(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.submit() runs.
        THEN self.client.store receives no calls and self.client.call receives no calls.
        """
        await self.submit(provider='local', local_name='Workstation', credential_id='', api_key='')
        self.client.store.assert_not_called(); self.client.call.assert_not_called()

    async def test_new_key_required_and_not_reflected_on_validation_failure(self):
        """
        GIVEN the console provider keys fixtures used by this case.
        WHEN self.submit() runs.
        THEN 'Enter an API key for the new credential' appears in body and '<dialog'
          appears in body.
        """
        body = await self.submit(api_key='')
        self.assertIn('Enter an API key for the new credential', body)
        self.assertIn('<dialog', body)
        self.assertIn('value="https://provider.test/v1"', body)
        self.store.save.assert_not_called()


if __name__ == '__main__':
    unittest.main()
