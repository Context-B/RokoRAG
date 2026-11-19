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
from app.services.docling_enrichment_settings import DoclingEnrichmentSettings, OPTIONS
from console.main import app as console_app


OFF = dict.fromkeys(OPTIONS, False)


class DoclingEnrichmentTests(unittest.TestCase):
    def test_service_defaults_off_and_rejects_cpu_activation(self):
        """
        GIVEN the Docling enrichments case configured with connection.
        WHEN service.effective() runs.
        THEN service defaults off and rejects CPU activation.
        """
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchall.return_value = []
        service = DoclingEnrichmentSettings('unused')
        with patch('app.services.docling_enrichment_settings.psycopg.connect', return_value=connection), \
             patch.dict('os.environ', {'ROKORAG_PARSING_GPU_UUID': ''}):
            self.assertEqual(service.effective(), OFF)
            with self.assertRaisesRegex(ValueError, 'Assign a GPU'):
                service.save({**OFF, 'code': True})

    def test_api_validates_two_boolean_choices_and_rejects_chart(self):
        """
        GIVEN a verified administrator session and GPU-backed Docling.
        WHEN the client reads settings and sends valid and invalid enrichment updates.
        THEN the API reports the current choices, saves valid booleans, and rejects
          string booleans and chart extraction.
        """
        app = FastAPI()
        app.include_router(router)
        service = MagicMock()
        service.choices.return_value = OFF
        service.gpu_available.return_value = True
        with TestClient(app) as client, verified_api_session(client), patch('app.api.routes.indexing.DoclingEnrichmentSettings', return_value=service):
            self.assertEqual(client.get('/indexing/docling/enrichments').json()['choices'], OFF)
            choice = {**OFF, 'code': True}
            self.assertEqual(client.put('/indexing/docling/enrichments', json=choice).status_code, 200)
            service.save.assert_called_once_with(choice)
            self.assertEqual(client.put('/indexing/docling/enrichments', json={**choice, 'formula': 'true'}).status_code, 422)
            self.assertEqual(client.put('/indexing/docling/enrichments', json={**choice, 'chart_extraction': True}).status_code, 422)

    def test_conversion_flags_and_picture_metadata_become_chunks(self):
        """
        GIVEN the Docling enrichments case configured with choice and fields.
        WHEN client.iter_chunks() runs.
        THEN fields['convert_to_formats'] equals ['json'] and all() is true.
        """
        choice = dict.fromkeys(OPTIONS, True)
        fields = DoclingApiClient._build_multipart_fields('pdf', do_ocr=False, enrichments=choice)
        self.assertEqual(fields['convert_to_formats'], ['json'])
        self.assertTrue(all(fields['convert_do_' + name] for name in ('code_enrichment', 'formula_enrichment')))
        self.assertFalse(fields['convert_do_chart_extraction'])
        self.assertFalse(fields['convert_do_picture_classification'])
        response = {'documents': [{'status': 'success', 'content': {'json_content': {
            'texts': [{'label': 'code', 'text': 'SELECT 1', 'code_language': 'sql'},
                      {'label': 'formula', 'text': 'x^2 + y^2'}],
            'pictures': [{'meta': {'classification': {'predictions': [{'class_name': 'bar chart'}]},
                                   'tabular_chart': {'title': 'Revenue', 'chart_data': {'table_cells': [
                                       {'text': 'Year'}, {'text': '2025'}, {'text': 'Sales'}, {'text': '42'}]}}}}]
        }}}], 'chunks': [{'text': 'ordinary text'}]}
        client = DoclingApiClient()

        def post(_url, _path, _fields, artifact):
            artifact.write(json.dumps(response).encode())
            return 200, ''

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'source.pdf'
            path.write_bytes(b'%PDF')
            with patch.object(client, '_require_models'), patch.object(client, '_post_multipart', side_effect=post), \
                 patch('app.dataservices.docling_api_client.DoclingOcrSettings.effective', return_value=False), \
                 patch('app.dataservices.docling_api_client.DoclingEnrichmentSettings.effective', return_value=choice):
                chunks = list(client.iter_chunks(str(path)))
        self.assertIn('ordinary text', chunks)
        self.assertTrue(any('SELECT 1' in item and 'sql' in item for item in chunks))
        self.assertTrue(any('x^2 + y^2' in item for item in chunks))
        self.assertFalse(any('bar chart' in item for item in chunks))
        self.assertFalse(any('Revenue' in item and '42' in item for item in chunks))

    def test_console_switches(self):
        """
        GIVEN GPU-backed Docling with enrichments disabled.
        WHEN an administrator opens the enrichment form and checks only code.
        THEN the page omits chart extraction and saves code on with formula off.
        """
        service = MagicMock()
        service.docling_enrichments.return_value = {'choices': OFF, 'gpu_available': True}
        identity = MagicMock()
        identity.get_state.return_value = SimpleNamespace(setup_required=False, identity_mode='local')
        from tests.console_auth_fixtures import administrator_session
        with TestClient(console_app) as client, administrator_session(), confirmed_native_audit(), patch('console.main.indexing_service', return_value=service), \
             patch('console.main.identity_bootstrap_service', return_value=identity):
            response = client.get('/admin/ai/parsing/enrichments')
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('Chart extraction', response.text)
            response = client.post('/admin/ai/parsing/enrichments', data={'code': 'on'})
            self.assertIn('settings saved', response.text)
            service.save_docling_enrichments.assert_called_once_with({
                'code': True, 'formula': False})


if __name__ == '__main__':
    unittest.main()
