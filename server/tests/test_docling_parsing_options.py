# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.console_auth_fixtures import confirmed_native_audit, verified_api_session

from app.api.routes.indexing import router
from app.dataservices.docling_api_client import DoclingApiClient
from app.services.docling_parsing_settings import DoclingParsingSettings
from app.services.docling_timeout_settings import DoclingTimeoutSettings
from console.main import app as console_app
from console.services.indexing_service import IndexingService


OFF = {'code': False, 'formula': False}


class ParsingOptionsTests(unittest.TestCase):
    def test_defaults_and_atomic_timeout_write(self):
        """
        GIVEN the Docling parsing options case configured with connection.
        WHEN service.get() runs.
        THEN service.get() equals the expected value and connect.call_count equals 2.
        """
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchall.return_value = []
        service = DoclingParsingSettings('unused')
        with patch('app.services.docling_parsing_settings.psycopg.connect', return_value=connection) as connect, \
             patch('app.services.docling_parsing_settings.DoclingEnrichmentSettings.gpu_available', return_value=True), \
             patch('app.services.docling_parsing_settings.settings', docling_do_ocr=True, docling_timeout_seconds=300):
            self.assertEqual(service.get(), {'audio_enabled': False, 'audio_available': False,
                                             'ocr_enabled': True, 'timeout_seconds': 300,
                                             'choices': OFF, 'gpu_available': True})
            service.save(False, {**OFF, 'code': True}, 600)
        self.assertEqual(connect.call_count, 2)  # one read and one transaction for all writes
        writes = connection.execute.call_args_list[1:]
        self.assertEqual(len(writes), 4)
        self.assertEqual(writes[0].args[1], ('docling_do_ocr', 'false'))
        self.assertEqual(writes[1].args[1], ('docling_timeout_seconds', '600'))
        self.assertEqual(writes[2].args[1], ('docling_enrichment_code', 'true'))

    def test_cpu_saves_ocr_without_changing_enrichments(self):
        """
        GIVEN the Docling parsing options case configured with connection.
        WHEN service.save() runs.
        THEN CPU saves OCR without changing enrichments.
        """
        connection = MagicMock()
        connection.__enter__.return_value = connection
        service = DoclingParsingSettings('unused')
        with patch('app.services.docling_parsing_settings.psycopg.connect', return_value=connection), \
             patch('app.services.docling_parsing_settings.DoclingEnrichmentSettings.gpu_available', return_value=False):
            service.save(False, None, 600)
            self.assertEqual(connection.execute.call_count, 2)
            with self.assertRaisesRegex(ValueError, 'without an assigned GPU'):
                service.save(True, OFF, 600)
            with self.assertRaisesRegex(ValueError, 'between 30 and 3600'):
                service.save(True, None, 0)

    def test_api_requires_boolean_and_complete_gpu_choices(self):
        """
        GIVEN GPU-backed Docling and a verified administrator session.
        WHEN the client reads the settings and submits complete and malformed updates.
        THEN the API saves valid OCR, timeout, and enrichment settings and rejects
          malformed or unsupported choices.
        """
        app = FastAPI()
        app.include_router(router)
        service = MagicMock()
        service.get.return_value = {'ocr_enabled': True, 'timeout_seconds': 300,
                                    'choices': OFF, 'gpu_available': True}
        with TestClient(app) as client, verified_api_session(client), patch('app.api.routes.indexing.DoclingParsingSettings', return_value=service):
            self.assertEqual(client.get('/indexing/docling/parsing-options').json()['ocr_enabled'], True)
            self.assertEqual(client.put('/indexing/docling/parsing-options', json={
                'ocr_enabled': False, 'timeout_seconds': 600, 'choices': OFF}).status_code, 200)
            service.save.assert_called_once_with(False, OFF, 600, None)
            self.assertEqual(client.put('/indexing/docling/parsing-options', json={
                'ocr_enabled': 'false', 'timeout_seconds': 600, 'choices': OFF}).status_code, 422)
            self.assertEqual(client.put('/indexing/docling/parsing-options', json={
                'ocr_enabled': False, 'timeout_seconds': 600, 'choices': {'code': True}}).status_code, 422)
            self.assertEqual(client.put('/indexing/docling/parsing-options', json={
                'ocr_enabled': False, 'timeout_seconds': 600, 'choices': {**OFF, 'chart_extraction': True}}).status_code, 422)
            self.assertEqual(client.put('/indexing/docling/parsing-options', json={
                'ocr_enabled': False, 'timeout_seconds': 3601, 'choices': OFF}).status_code, 422)

    def test_console_one_form_gpu_and_cpu(self):
        """
        GIVEN an authenticated Console with deployment-specific Docling settings.
        WHEN an administrator opens and submits the parsing form in GPU and CPU
          configurations.
        THEN the form shows the relevant controls and sends settings appropriate to the
          assigned device.
        """
        service = MagicMock()
        service.docling_parsing_options.return_value = {'audio_available': True, 'audio_enabled': False, 'ocr_enabled': True, 'timeout_seconds': 300,
                                                        'choices': OFF, 'gpu_available': True}
        identity = MagicMock()
        identity.get_state.return_value = SimpleNamespace(setup_required=False, identity_mode='local')
        from tests.console_auth_fixtures import administrator_session
        with TestClient(console_app) as client, administrator_session(), confirmed_native_audit(), patch('console.main.indexing_service', return_value=service), \
             patch('console.main.identity_bootstrap_service', return_value=identity):
            page = client.get('/admin/ai?tab=parsing')
            self.assertEqual(page.text.count('id="docling-options"'), 1)
            self.assertIn('>Pipeline Config</h2>', page.text)
            self.assertIn('aria-label="Pipeline Config settings"', page.text)
            form = client.get('/admin/ai/parsing/options')
            self.assertIn('name="ocr_enabled"', form.text)
            self.assertIn('hx-get="/admin/ai/parsing/model-status" hx-trigger="load, every 5s" hx-target="this"', form.text)
            self.assertIn('name="ocr_enabled" class="mt-1" data-saved-checked="true" checked', form.text)
            self.assertEqual(form.text.count('<input type="checkbox"'), 4)
            self.assertIn('name="timeout_seconds" min="30" max="3600"', form.text)
            self.assertIn('value="300" data-saved-value="300"', form.text)
            self.assertNotIn('Chart extraction', form.text)
            self.assertEqual(form.text.count('Save parsing options'), 1)
            self.assertIn('button type="submit" disabled', form.text)

            def save_options(ocr_enabled, choices, timeout_seconds, audio_enabled):
                service.docling_parsing_options.return_value = {
                    'audio_available': True, 'audio_enabled': audio_enabled, 'ocr_enabled': ocr_enabled, 'timeout_seconds': timeout_seconds,
                    'choices': choices, 'gpu_available': True}

            service.save_docling_parsing_options.side_effect = save_options
            saved = client.post('/admin/ai/parsing/options', data={
                'ocr_enabled': 'on', 'timeout_seconds': '600', 'code': 'on', 'audio_enabled': 'on'})
            service.save_docling_parsing_options.assert_called_once_with(True, {**OFF, 'code': True}, 600, True)
            self.assertIn('name="code" class="mt-1" data-saved-checked="true" checked', saved.text)
            self.assertIn('button type="submit" disabled', saved.text)
            self.assertIn('value="600" data-saved-value="600"', saved.text)
            service.docling_parsing_options.return_value['gpu_available'] = False
            client.post('/admin/ai/parsing/options', data={'timeout_seconds': '300'})
            service.save_docling_parsing_options.assert_called_with(False, None, 300, False)
            rejected = client.post('/admin/ai/parsing/options', data={
                'timeout_seconds': '300', 'chart_extraction': 'on'})
            self.assertIn('Invalid parsing option', rejected.text)
            service.docling_parsing_options.return_value.update(audio_available=False, audio_enabled=False, choices=OFF)
            with patch('console.main.windows_runtime', return_value=True):
                unavailable = client.get('/admin/ai/parsing/options')
            self.assertIn('Audio transcription — Not installed', unavailable.text)
            self.assertIn('Run Setup and select “Install audio transcription”', unavailable.text)
            self.assertNotIn('name="audio_enabled"', unavailable.text)

    def test_console_put_body_omits_gpu_choices_on_cpu(self):
        """
        GIVEN the Docling parsing options fixtures used by this case.
        WHEN save_docling_parsing_options() runs.
        THEN console put body omits GPU choices on CPU.
        """
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"ocr_enabled":false,"choices":{},"gpu_available":false}'
        with patch('console.services.indexing_service.urlopen', return_value=response) as send:
            IndexingService('http://rokorag').save_docling_parsing_options(False, None, 600)
        request = send.call_args.args[0]
        self.assertEqual(json.loads(request.data), {'ocr_enabled': False, 'timeout_seconds': 600})

    def test_runtime_timeout_reads_saved_value_and_falls_back_to_config(self):
        """
        GIVEN the Docling parsing options case configured with connection.
        WHEN service.effective() runs.
        THEN service.effective() equals 300 and service.effective() equals 600.
        """
        connection = MagicMock()
        connection.__enter__.return_value = connection
        service = DoclingTimeoutSettings('unused')
        with patch('app.services.docling_timeout_settings.psycopg.connect', return_value=connection), \
             patch('app.services.docling_timeout_settings.settings', docling_timeout_seconds=300):
            connection.execute.return_value.fetchone.return_value = None
            self.assertEqual(service.effective(), 300)
            connection.execute.return_value.fetchone.return_value = ('600',)
            self.assertEqual(service.effective(), 600)
            connection.execute.return_value.fetchone.return_value = ('3601',)
            with self.assertRaisesRegex(ValueError, 'between 30 and 3600'):
                service.effective()

    def test_each_new_http_request_uses_current_runtime_timeout(self):
        """
        GIVEN the Docling parsing options case configured with connection.
        WHEN client._post_multipart() runs.
        THEN each new HTTP request uses current runtime timeout.
        """
        connection = MagicMock()
        connection.getresponse.return_value.status = 200
        connection.getresponse.return_value.read.return_value = b'{}'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'source.pdf'
            path.write_bytes(b'%PDF')
            with patch('app.dataservices.docling_api_client.http.client.HTTPConnection',
                       return_value=connection) as factory, \
                 patch('app.dataservices.docling_api_client.DoclingTimeoutSettings.effective',
                       side_effect=[600, 300]):
                client = DoclingApiClient()
                client._post_multipart('http://docling:5001/v1/convert/file', path, {})
                client._post_multipart('http://docling:5001/v1/convert/file', path, {})
        self.assertEqual([call.kwargs['timeout'] for call in factory.call_args_list], [600, 300])


if __name__ == '__main__':
    unittest.main()
