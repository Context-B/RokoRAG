# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import unittest
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.console_auth_fixtures import confirmed_native_audit, verified_api_session

from app.api.routes.indexing import router
from app.dataservices.docling_api_client import DoclingApiClient
from app.services.docling_ocr_settings import DoclingOcrSettings
from app.services.persistence_service import PersistenceService
from console.main import app as console_app
from console.services.indexing_service import IndexingService


class OcrSettingTests(unittest.TestCase):
    def test_saved_setting_overrides_default_and_can_save_both_values(self):
        """
        GIVEN the Docling OCR setting case configured with connection.
        WHEN service.effective() runs.
        THEN service.effective() is true and service.effective() is expected.
        """
        connection = MagicMock()
        connection.__enter__.return_value = connection
        service = DoclingOcrSettings('unused')
        with patch('app.services.docling_ocr_settings.psycopg.connect', return_value=connection), \
             patch('app.services.docling_ocr_settings.settings', docling_do_ocr=True):
            connection.execute.return_value.fetchone.return_value = None
            self.assertTrue(service.effective())
            for stored, expected in [('false', False), ('true', True)]:
                connection.execute.return_value.fetchone.return_value = (stored,)
                self.assertIs(service.effective(), expected)
            for enabled, stored in [(False, 'false'), (True, 'true')]:
                service.save(enabled)
                self.assertEqual(connection.execute.call_args.args[1], ('docling_do_ocr', stored))

    def test_api_validates_boolean_and_reports_saved_choice(self):
        """
        GIVEN a verified administrator session and a deployment default with OCR
          enabled.
        WHEN the client reads an explicit saved choice and then the fallback, and
          submits OCR updates.
        THEN the API distinguishes saved and default values and accepts only a JSON
          boolean.
        """
        app = FastAPI()
        app.include_router(router)
        service = MagicMock()
        service.saved.return_value = False
        with TestClient(app) as client, verified_api_session(client), \
             patch('app.api.routes.indexing.DoclingOcrSettings', return_value=service), \
             patch('app.api.routes.indexing.settings', docling_do_ocr=True):
            self.assertEqual(client.get('/indexing/docling/ocr').json(),
                             {'enabled': False, 'saved': False})
            service.saved.return_value = None
            self.assertEqual(client.get('/indexing/docling/ocr').json(),
                             {'enabled': True, 'saved': None})
            self.assertEqual(client.put('/indexing/docling/ocr', json={'enabled': True}).status_code, 200)
            service.save.assert_called_once_with(True)
            self.assertEqual(client.put('/indexing/docling/ocr', json={'enabled': 'false'}).status_code, 422)

    def test_disabled_ocr_disables_forced_ocr_in_request(self):
        """
        GIVEN the Docling OCR setting fixtures used by this case.
        WHEN DoclingApiClient._build_multipart_fields() runs.
        THEN disabled OCR disables forced OCR in request.
        """
        with patch('app.dataservices.docling_api_client.settings',
                   SimpleNamespace(docling_do_ocr=True, docling_force_ocr=True,
                                   docling_ocr_engine='auto', docling_ocr_lang='en',
                                   docling_table_mode='fast', docling_pipeline='standard')):
            fields = DoclingApiClient._build_multipart_fields('pdf', do_ocr=False)
        self.assertFalse(fields['convert_do_ocr'])
        self.assertFalse(fields['convert_force_ocr'])

    def test_completed_generation_records_ocr_choice(self):
        """
        GIVEN the Docling OCR setting case configured with connection and request.
        WHEN finish_generation() runs.
        THEN completed generation records OCR choice.
        """
        connection = MagicMock()
        document_id, generation_id = uuid4(), uuid4()
        connection.execute.side_effect = [
            SimpleNamespace(fetchone=lambda: (document_id, 'embedding_pending')),
            SimpleNamespace(fetchone=lambda: (1,)),
            MagicMock(), MagicMock(),
        ]
        request = {'event': {'file_path': '/docs/a.pdf'}, 'generation_id': str(generation_id),
                   'chunk_count': 1, 'ocr_requested': False}
        request['profile'] = {'preparation_id': 'ocr-test'}
        with patch('app.services.index_version_service.publish_file_generation') as publish:
            result = PersistenceService(connection=connection).finish_generation(request)
        publish.assert_called_once_with(connection, document_id, generation_id, request['profile'], None)
        self.assertEqual(result['status'], 'indexed')
        query, params = connection.execute.call_args_list[2].args
        self.assertIn('ocr_requested=CASE', query)
        self.assertEqual(params[-2:], (False, document_id))


class OcrConsoleTests(unittest.TestCase):
    def test_console_sends_boolean_put_payload(self):
        """
        GIVEN the Docling OCR setting fixtures used by this case.
        WHEN save_docling_ocr() runs.
        THEN the expected value is false and request.get_method() equals 'PUT'.
        """
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"enabled":false,"saved":false}'
        with patch('console.services.indexing_service.urlopen', return_value=response) as send:
            self.assertFalse(IndexingService('http://rokorag').save_docling_ocr(False)['enabled'])
        request = send.call_args.args[0]
        self.assertEqual(request.get_method(), 'PUT')
        self.assertEqual(json.loads(request.data), {'enabled': False})

    def test_parsing_tab_loads_and_saves_ocr_choice(self):
        """
        GIVEN a Console administrator and an explicitly disabled saved OCR choice.
        WHEN the administrator opens the parsing tab and submits valid and invalid OCR
          values.
        THEN the disabled choice is selected, a valid toggle saves, and an invalid value
          leaves the saved setting alone.
        """
        service = MagicMock()
        service.docling_ocr.return_value = {'enabled': False, 'saved': False}
        identity = MagicMock()
        identity.get_state.return_value = SimpleNamespace(setup_required=False, identity_mode='local')
        from tests.console_auth_fixtures import administrator_session
        with TestClient(console_app) as client, administrator_session(), confirmed_native_audit(), \
             patch('console.main.indexing_service', return_value=service), \
             patch('console.main.identity_bootstrap_service', return_value=identity):
            page = client.get('/admin/ai?tab=parsing')
            self.assertEqual(page.status_code, 200)
            self.assertIn('id="docling-options"', page.text)
            choice = client.get('/admin/ai/parsing/ocr')
            self.assertIn('value="false" selected', choice.text)
            saved = client.post('/admin/ai/parsing/ocr', data={'enabled': 'true'})
            self.assertIn('OCR setting saved', saved.text)
            service.save_docling_ocr.assert_called_once_with(True)
            invalid = client.post('/admin/ai/parsing/ocr', data={'enabled': 'invalid'})
            self.assertIn('Choose whether OCR', invalid.text)
            self.assertEqual(service.save_docling_ocr.call_count, 1)


if __name__ == '__main__':
    unittest.main()
