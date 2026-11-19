# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import importlib
import importlib.util
import os
import unittest
from unittest.mock import patch

from console.services.fastembed_model_service import FastEmbedModelService


class FastEmbedRuntimeClientTests(unittest.TestCase):
    def test_runtime_device_uses_short_health_timeout(self) -> None:
        """
        GIVEN the FastEmbed runtime status case configured with client.
        WHEN client.runtime_device() runs.
        THEN runtime device uses short health timeout.
        """
        client = FastEmbedModelService('http://fastembed:8020')
        with patch.object(client, '_request', return_value={'status': 'ok', 'device': 'cpu'}) as request:
            self.assertEqual(client.runtime_device(), 'cpu')
        request.assert_called_once_with('GET', '/health', timeout_seconds=3)
        with patch.object(client, '_request', return_value={'status': 'ok', 'device': 'cuda'}):
            self.assertEqual(client.runtime_device(), 'cuda')
        with patch.object(client, '_request', return_value={'status': 'ok'}):
            self.assertIsNone(client.runtime_device())


@unittest.skipUnless(importlib.util.find_spec('fastembed'), 'FastEmbed service extra required')
class FastEmbedHealthTests(unittest.TestCase):
    def test_health_reports_verified_runtime_device(self) -> None:
        """
        GIVEN the FastEmbed runtime status fixtures used by this case.
        WHEN service.health() runs.
        THEN health reports verified runtime device.
        """
        with patch.dict(os.environ, FASTEMBED_DEVICE='cpu'):
            service = importlib.import_module('fastembed_service.main')
        with patch.object(service, 'runtime_failure', None):
            with patch.object(service.model_manager, 'cuda', False):
                self.assertEqual(service.health(), {'status': 'ok', 'device': 'cpu'})
            with patch.object(service.model_manager, 'cuda', True):
                self.assertEqual(service.health(), {'status': 'ok', 'device': 'cuda'})
