# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import asyncio
import logging
import json
from io import BytesIO
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.dataservices.docling_api_client import DoclingApiClient, ParserBusy, NoExtractableText
from app.dataservices import docling_api_client


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_excess_conversion_is_rejected_before_reading_upload(self):
        """
        GIVEN the parser backpressure case configured with app and scope.
        WHEN send() runs.
        THEN excess conversion is rejected before reading upload.
        """
        with patch.dict(sys.modules, {'docling_serve.app': SimpleNamespace(create_app=lambda: None)}):
            Admission = runpy.run_path('deployment/docling/bounded_app.py')['Admission']
        entered, release = asyncio.Event(), asyncio.Event()
        async def upstream(scope, receive, send):
            entered.set()
            await release.wait()
        app = Admission(upstream)
        scope = {'type': 'http', 'method': 'POST', 'path': '/v1/chunk/hierarchical/file'}
        first = asyncio.create_task(app(scope, AsyncMock(), AsyncMock()))
        await entered.wait()
        receive, send = AsyncMock(), AsyncMock()
        try:
            async def logged_send(message):
                if message['type'] == 'http.response.start':
                    logging.getLogger('uvicorn.access').info('capacity response')
                await send(message)
            with self.assertNoLogs('uvicorn.access', level='INFO'):
                await app(scope, receive, logged_send)
            receive.assert_not_called()
            self.assertEqual(send.call_args_list[0].args[0]['status'], 503)
        finally:
            release.set()
            await first
        self.assertFalse(app.busy)
        with self.assertLogs('uvicorn.access', level='ERROR'):
            logging.getLogger('uvicorn.access').error('actual failure remains visible')


class ParserSettingsTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        for target, kwargs in (
            ('DoclingEnrichmentSettings.effective', {'return_value': {'code': False, 'formula': False}}),
            ('DoclingOcrSettings.effective', {'side_effect': lambda: docling_api_client.settings.docling_do_ocr}),
        ):
            resolver = patch('app.dataservices.docling_api_client.' + target, **kwargs)
            resolver.start()
            self.addCleanup(resolver.stop)


class BusyParserTests(ParserSettingsTestCase):
    def test_busy_wait_retains_input_and_response_artifact_without_logging(self):
        """
        GIVEN the parser backpressure fixtures used by this case.
        WHEN artifact.write() runs.
        THEN busy wait retains input and response artifact without logging.
        """
        artifacts, stages = [], []
        def post(url, path, fields, artifact):
            artifacts.append(artifact)
            if len(artifacts) < 3:
                raise ParserBusy()
            artifact.write(b'{"chunks":[{"text":"success"}]}')
            return 200, ''
        stop = Mock()
        stop.is_set.return_value = False
        with patch.object(DoclingApiClient, '_post_multipart', side_effect=post) as request, self.assertNoLogs(level='INFO'):
            chunks = list(DoclingApiClient().iter_chunks('file.pdf', stop=stop, progress=stages.append))
        self.assertEqual(chunks, ['success'])
        self.assertEqual(request.call_count, 3)
        self.assertTrue(all(call.args[0].endswith('/v1/chunk/hierarchical/file') for call in request.call_args_list))
        self.assertTrue(all(a is artifacts[0] for a in artifacts))
        self.assertEqual(stop.wait.call_count, 2)
        self.assertIn({'stage': 'Waiting for parser'}, stages)

    def test_cancellation_interrupts_capacity_wait(self):
        """
        GIVEN the parser backpressure case configured with stop.
        WHEN DoclingApiClient().iter_chunks() runs.
        THEN InterruptedError is raised and request.call_count equals 1.
        """
        stop = Mock()
        stop.is_set.return_value = True
        with patch.object(DoclingApiClient, '_post_multipart', side_effect=ParserBusy()) as request:
            with self.assertRaises(InterruptedError):
                list(DoclingApiClient().iter_chunks('file.pdf', stop=stop))
        self.assertEqual(request.call_count, 1)

    def test_unmarked_service_failure_is_not_treated_as_capacity(self):
        """
        GIVEN the parser backpressure fixtures used by this case.
        WHEN DoclingApiClient().iter_chunks() runs.
        THEN unmarked service failure is not treated as capacity.
        """
        from urllib.error import HTTPError
        with patch.object(DoclingApiClient, '_post_multipart', return_value=(503, '')):
            with self.assertRaises(HTTPError):
                list(DoclingApiClient().iter_chunks('file.pdf'))


class OcrFallbackTests(ParserSettingsTestCase):
    def test_empty_pdf_retries_full_page_ocr_with_same_artifact(self):
        """
        GIVEN parser backpressure with same artifact.
        WHEN DoclingApiClient().iter_chunks() runs.
        THEN empty PDF retries full page OCR with same artifact.
        """
        attempts, artifacts = [], []
        def post(url, path, fields, artifact):
            attempts.append(dict(fields))
            artifacts.append(artifact)
            body = {'chunks': [{'text': '  '}], 'padding': 'x' * 200} if len(attempts) == 1 else {'chunks': [{'text': 'Recovered text'}]}
            artifact.write(json.dumps(body).encode())
            return 200, ''
        with patch('app.dataservices.docling_api_client.settings', docling_do_ocr=True, docling_force_ocr=False), patch.object(DoclingApiClient, '_post_multipart', side_effect=post):
            self.assertEqual(list(DoclingApiClient().iter_chunks('scan.pdf')), ['Recovered text'])
        self.assertEqual([a['convert_force_ocr'] for a in attempts], [False, True])
        self.assertIs(artifacts[0], artifacts[1])

    def test_fallback_is_bounded_and_respects_ocr_configuration(self):
        """
        GIVEN the parser backpressure fixtures used by this case.
        WHEN artifact.write() runs.
        THEN fallback is bounded and respects OCR configuration.
        """
        for path, enabled, forced, expected in [('scan.pdf', True, False, 2), ('scan.pdf', False, False, 1), ('scan.pdf', True, True, 1), ('file.docx', True, False, 1)]:
            with self.subTest(path=path, enabled=enabled, forced=forced):
                def post(url, path, fields, artifact):
                    artifact.write(b'{"chunks":[]}')
                    return 200, ''
                with patch('app.dataservices.docling_api_client.settings', docling_do_ocr=enabled, docling_force_ocr=forced), patch.object(DoclingApiClient, '_post_multipart', side_effect=post) as request:
                    with self.assertRaisesRegex(NoExtractableText, 'no chunk text'):
                        list(DoclingApiClient().iter_chunks(path))
                self.assertEqual(request.call_count, expected)

    def test_ocr_choice_is_snapshotted_for_request_metadata(self):
        """
        GIVEN the parser backpressure fixtures used by this case.
        WHEN DoclingApiClient().iter_chunks() runs.
        THEN OCR choice is snapshotted for request metadata.
        """
        context, attempts = {}, []
        def post(url, path, fields, artifact):
            attempts.append(dict(fields))
            artifact.write(b'{"chunks":[{"text":"text"}]}')
            return 200, ''
        with patch('app.dataservices.docling_api_client.DoclingOcrSettings.effective', return_value=False), \
             patch.object(DoclingApiClient, '_post_multipart', side_effect=post):
            self.assertEqual(list(DoclingApiClient().iter_chunks('file.pdf', ocr_context=context)), ['text'])
        self.assertIs(context['ocr_requested'], False)
        self.assertIs(attempts[0]['convert_do_ocr'], False)

    def test_cancellation_prevents_fallback_submission(self):
        """
        GIVEN the parser backpressure fixtures used by this case.
        WHEN artifact.write() runs.
        THEN cancellation prevents fallback submission.
        """
        def post(url, path, fields, artifact):
            artifact.write(b'{"chunks":[]}')
            return 200, ''
        with patch('app.dataservices.docling_api_client.settings', docling_do_ocr=True, docling_force_ocr=False), patch.object(DoclingApiClient, '_post_multipart', side_effect=post) as request:
            with self.assertRaises(InterruptedError):
                list(DoclingApiClient().iter_chunks('scan.pdf', check=Mock(side_effect=[None, InterruptedError()])))
        self.assertEqual(request.call_count, 1)


class ArtifactTests(ParserSettingsTestCase):
    def test_partial_conversion_yields_text_before_reporting_incomplete(self):
        """
        GIVEN the parser backpressure fixtures used by this case.
        WHEN next() runs.
        THEN next() equals expected and request.call_count equals 1.
        """
        for texts in (['first', 'second'], []):
            with self.subTest(texts=texts):
                def post(url, path, fields, artifact):
                    artifact.write(json.dumps({'documents': [{'status': 'partial_success'}],
                                               'chunks': [{'text': t} for t in texts]}).encode())
                    return 200, ''
                with patch.object(DoclingApiClient, '_post_multipart', side_effect=post) as request:
                    chunks = DoclingApiClient().iter_chunks('file.pdf')
                    for expected in texts:
                        self.assertEqual(next(chunks), expected)
                    with self.assertRaisesRegex(ValueError, 'partial_success') as error:
                        next(chunks)
                    self.assertNotIsInstance(error.exception, NoExtractableText)
                    self.assertEqual(request.call_count, 1)

    def test_conversion_failure_is_not_a_no_text_outcome(self):
        """
        GIVEN the parser backpressure fixtures used by this case.
        WHEN artifact.write() runs.
        THEN conversion failure is not a no text outcome.
        """
        def post(url, path, fields, artifact):
            artifact.write(b'{"documents":[{"status":"failure"}],"chunks":[]}')
            return 200, ''
        with patch.object(DoclingApiClient, '_post_multipart', side_effect=post):
            with self.assertRaisesRegex(ValueError, 'conversion status: failure'):
                list(DoclingApiClient().iter_chunks('file.pdf'))

    def spool(self, body, limit):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'small.html'
            source.write_text('hello')
            response = BytesIO(body)
            response.status = 200
            connection = Mock()
            connection.getresponse.return_value = response
            with patch('http.client.HTTPConnection', return_value=connection), \
                 patch('app.dataservices.docling_api_client.DoclingTimeoutSettings.effective', return_value=300), patch.dict(
                os.environ, DOCLING_ARTIFACT_BYTES=str(limit)
            ), tempfile.TemporaryFile() as artifact:
                try:
                    return DoclingApiClient()._post_multipart('http://test/v1/chunk/hierarchical/file', source, {}, artifact)
                finally:
                    connection.close.assert_called_once()

    def test_disk_cap_stops_large_response(self):
        """
        GIVEN the parser backpressure fixtures used by this case.
        WHEN self.spool() runs.
        THEN disk cap stops large response.
        """
        with self.assertRaisesRegex(ValueError, 'DOCLING_ARTIFACT_BYTES'):
            self.spool(b' ' * 100000, 1000)

    def test_scalar_cap_prevents_large_string_allocation(self):
        """
        GIVEN the parser backpressure fixtures used by this case.
        WHEN self.spool() runs.
        THEN scalar cap prevents large string allocation.
        """
        with self.assertRaisesRegex(ValueError, 'oversized JSON string'):
            self.spool(b'{"text":"' + b'x' * 300000 + b'"}', 1000000)

    def test_valid_response_is_spooled(self):
        """
        GIVEN the parser backpressure fixtures used by this case.
        WHEN self.spool() runs.
        THEN valid response is spooled.
        """
        self.assertEqual(self.spool(b'{"chunks":[{"text":"hello"}]}', 1000), (200, ''))
