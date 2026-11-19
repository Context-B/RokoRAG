# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.config import load_settings
from app.dataservices.docling_api_client import DoclingApiClient
from shared.docling_config import load_docling_overrides
from scripts.deployment import docker_operations as swarm
from tests.test_swarm_deploy import configuration


class DoclingConfigTests(unittest.TestCase):
    def test_deployed_config_requests_rapidocr_and_preserves_ocr_controls(self):
        """
        GIVEN the Docling config fixtures used by this case.
        WHEN DoclingApiClient._build_multipart_fields() runs.
        THEN deployed config requests rapidocr and preserves OCR controls.
        """
        with patch.dict(os.environ, ROKORAG_DOCLING_CONFIG=str(Path('deployment/docling.toml').resolve())):
            settings = load_settings()
        with patch('app.dataservices.docling_api_client.settings', settings):
            fields = DoclingApiClient._build_multipart_fields('image')
        self.assertEqual(fields['convert_ocr_preset'], 'rapidocr')
        self.assertEqual(fields['convert_ocr_lang'], settings.docling_ocr_lang)
        self.assertEqual(fields['convert_force_ocr'], settings.docling_force_ocr)

    def test_comments_preserve_defaults_and_uncommenting_changes_requests(self):
        """
        GIVEN the Docling config fixtures used by this case.
        WHEN load_docling_overrides() runs.
        THEN comments preserve defaults and uncommenting changes requests.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'docling.toml'
            path.write_text('# ocr_engine = "tesseract"\n')
            self.assertEqual(load_docling_overrides(path), {})
            with patch.dict(os.environ, ROKORAG_DOCLING_CONFIG=str(path)):
                self.assertEqual(load_settings().docling_ocr_engine, 'auto')
                path.write_text('ocr_engine = "tesseract"\nocr_lang = "eng"\nempty_pdf_ocr_fallback = false\n')
                settings = load_settings()
                self.assertFalse(settings.docling_empty_pdf_ocr_fallback)
                with patch('app.dataservices.docling_api_client.settings', settings):
                    fields = DoclingApiClient._build_multipart_fields('pdf')
                self.assertEqual(fields['convert_ocr_engine'], 'tesseract')
                self.assertEqual(fields['convert_ocr_preset'], 'tesseract')
                self.assertEqual(fields['convert_ocr_lang'], 'eng')

    def test_timeout_config_overrides_environment(self):
        """
        GIVEN the Docling config fixtures used by this case.
        WHEN load_settings() runs.
        THEN load_settings().docling_timeout_seconds equals 420.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'docling.toml'
            path.write_text('timeout_seconds = 420\n')
            with patch.dict(os.environ, ROKORAG_DOCLING_CONFIG=str(path), DOCLING_TIMEOUT_SECONDS='120'):
                self.assertEqual(load_settings().docling_timeout_seconds, 420)

    def test_invalid_settings_are_rejected(self):
        """
        GIVEN the Docling config fixtures used by this case.
        WHEN load_docling_overrides() runs.
        THEN invalid settings are rejected.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'docling.toml'
            for content in ['ocr_engine = "unknown"', 'do_ocr = "false"', 'ocr_language = "en"', 'timeout_seconds = 0', 'timeout_seconds = true']:
                path.write_text(content)
                with self.assertRaises(ValueError):
                    load_docling_overrides(path)

    def test_installer_mounts_same_commented_config_for_all_consumers(self):
        """
        GIVEN the Docling config fixtures used by this case.
        WHEN swarm.render() runs.
        THEN service['environment']['ROKORAG_DOCLING_CONFIG'] equals
          '/run/configs/docling.toml' and len() equals 1.
        """
        stack, _, assets = swarm.render(configuration())
        sources = []
        for name in ('rokorag', 'indexing-worker', 'scan-worker'):
            service = stack['services'][name]
            self.assertEqual(service['environment']['ROKORAG_DOCLING_CONFIG'], '/run/configs/docling.toml')
            sources.append(next(m['source'] for m in service['configs'] if m['target'] == '/run/configs/docling.toml'))
        self.assertEqual(len(set(sources)), 1)
        self.assertEqual(assets[sources[0]], Path('deployment/docling.toml').read_bytes())
