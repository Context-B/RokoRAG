# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from console.main import app
from console.parsing_resources import parsing_resources
from tests.console_auth_fixtures import administrator_session


class ParsingResourcesTests(unittest.TestCase):
    def test_reads_deployment_assignment_and_capacity(self):
        """
        GIVEN the parsing resources fixtures used by this case.
        WHEN parsing_resources() runs.
        THEN resources.gpu_uuid equals 'GPU-123' and resources.capacity equals 6.
        """
        resources = parsing_resources({'ROKORAG_PARSING_GPU_UUID': 'GPU-123',
                                       'ROKORAG_PARSING_REPLICAS': '2',
                                       'ROKORAG_PARSING_WORKERS': '3'})
        self.assertEqual(resources.gpu_uuid, 'GPU-123')
        self.assertEqual(resources.capacity, 6)

    def test_missing_and_invalid_deployment_values_are_errors(self):
        """
        GIVEN the parsing resources fixtures used by this case.
        WHEN parsing_resources() runs.
        THEN missing and invalid deployment values are errors.
        """
        for values in ({},
                       {'ROKORAG_PARSING_GPU_UUID': '', 'ROKORAG_PARSING_REPLICAS': '0', 'ROKORAG_PARSING_WORKERS': '1'},
                       {'ROKORAG_PARSING_GPU_UUID': '', 'ROKORAG_PARSING_REPLICAS': '2', 'ROKORAG_PARSING_WORKERS': 'five'},
                       {'ROKORAG_PARSING_GPU_UUID': '', 'ROKORAG_PARSING_REPLICAS': '65', 'ROKORAG_PARSING_WORKERS': '1'}):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, 'Redeploy'):
                parsing_resources(values)

    def test_tab_shows_cpu_gpu_and_redeployment_guidance(self):
        """
        GIVEN CPU, GPU, and invalid parsing deployment configurations.
        WHEN the administrator opens the parsing tab for each.
        THEN the page shows the device and configured capacity with redeployment
          guidance, or an error for missing settings.
        """
        identity = MagicMock()
        identity.get_state.return_value = SimpleNamespace(setup_required=False, identity_mode='local')
        with TestClient(app) as client, administrator_session(), patch('console.main.identity_bootstrap_service', return_value=identity):
            base = {'ROKORAG_PARSING_REPLICAS': '2', 'ROKORAG_PARSING_WORKERS': '3'}
            for gpu, expected in [('', 'Processing device: <strong>CPU</strong>'),
                                  ('GPU-123', 'Assigned GPU: GPU-123')]:
                with patch.dict('os.environ', {**base, 'ROKORAG_PARSING_GPU_UUID': gpu}):
                    page = client.get('/admin/ai?tab=parsing')
                self.assertEqual(page.status_code, 200)
                self.assertIn(expected, page.text)
                self.assertIn('2 replicas × 3 workers = 6 concurrent conversions', page.text)
                self.assertIn('redeploy to change them', page.text)
            with patch.dict('os.environ', {'ROKORAG_PARSING_GPU_UUID': ''}, clear=True):
                page = client.get('/admin/ai?tab=parsing')
            self.assertIn('Parsing deployment settings are missing or invalid', page.text)
            self.assertNotIn('concurrent conversions', page.text)


if __name__ == '__main__':
    unittest.main()
