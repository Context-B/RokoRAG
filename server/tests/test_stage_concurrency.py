# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import asyncio
import os
import runpy
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from deployment.swarm.concurrency import configure, validate, replica_layout
from scripts.deployment.docker_operations import render
from tests.test_swarm_deploy import configuration


class ConfigurationTests(unittest.TestCase):
    def test_independent_choices_and_validation(self):
        """
        GIVEN the stage concurrency fixtures used by this case.
        WHEN validate() runs.
        THEN result equals the expected value and ValueError is raised.
        """
        with patch('builtins.input', side_effect=['3', '8', '9', '6', '']):
            result = configure({})
        self.assertEqual(result, {'PIPELINE_QUEUE_COUNT': '8', 'PARSING_CONCURRENCY': '6', 'EMBEDDING_CONCURRENCY': '1'})
        validate(result)
        for value in ('0', '5', '-1', '1.5'):
            with self.assertRaises(ValueError):
                validate({'PARSING_CONCURRENCY': value})
        with self.assertRaises(ValueError):
            validate({'PARSING_CONCURRENCY': '3', 'PIPELINE_QUEUE_COUNT': '2'})

    def test_replica_layout_preserves_all_supported_totals(self):
        """
        GIVEN the stage concurrency fixtures used by this case.
        WHEN replica_layout() runs.
        THEN replica layout preserves all supported totals.
        """
        for total in range(1, 65):
            replicas, workers = replica_layout(total)
            self.assertEqual(replicas * workers, total)
            self.assertEqual(workers, max(n for n in range(1, 5) if total % n == 0))
        self.assertEqual(replica_layout(10), (5, 2))

    def test_pipeline_limits_and_reduced_defaults(self):
        """
        GIVEN the stage concurrency fixtures used by this case.
        WHEN validate() runs.
        THEN pipeline limits and reduced defaults.
        """
        for value in ('0', '3', '65', '-1', '4.5'):
            with self.assertRaises(ValueError):
                validate({'PIPELINE_QUEUE_COUNT': value})
        validate({'PIPELINE_QUEUE_COUNT': '64', 'PARSING_CONCURRENCY': '64'})
        with patch('builtins.input', side_effect=['4', '', '']):
            result = configure({'PIPELINE_QUEUE_COUNT': '8', 'PARSING_CONCURRENCY': '8'})
        self.assertEqual(result['PARSING_CONCURRENCY'], '4')
        validate(result)

    def test_render_sets_stage_limits_and_pipeline_replicas(self):
        """
        GIVEN the stage concurrency fixtures used by this case.
        WHEN render() runs.
        THEN render sets stage limits and pipeline replicas.
        """
        config = configuration()
        config['settings'].update(PIPELINE_QUEUE_COUNT='8', PARSING_CONCURRENCY='6', EMBEDDING_CONCURRENCY='2')
        stack, _, _ = render(config)
        self.assertEqual(stack['services']['docling']['environment']['DOCLING_SERVE_ENG_LOC_NUM_WORKERS'], '3')
        self.assertEqual(stack['services']['fastembed']['environment']['EMBEDDING_CONCURRENCY'], '2')
        self.assertEqual(stack['services']['indexing-worker']['deploy']['replicas'], 8)
        self.assertEqual(stack['services']['docling']['deploy']['replicas'], 2)
        console_env = stack['services']['console']['environment']
        self.assertEqual(console_env['ROKORAG_PARSING_GPU_UUID'], '')
        self.assertEqual(console_env['ROKORAG_PARSING_REPLICAS'], '2')
        self.assertEqual(console_env['ROKORAG_PARSING_WORKERS'],
                         stack['services']['docling']['environment']['DOCLING_SERVE_ENG_LOC_NUM_WORKERS'])
        self.assertEqual(stack['services']['fastembed']['deploy']['replicas'], 1)
        for name in ('docling', 'fastembed'):
            self.assertTrue(stack['services'][name]['ports'])
            self.assertTrue(all(port['mode'] == 'ingress' for port in stack['services'][name]['ports']))


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_requests_admitted_third_rejected_and_cancellation_releases_slot(self):
        """
        GIVEN the stage concurrency case configured with scope.
        WHEN asyncio.create_task() runs.
        THEN app.busy equals 2 and receive receives no calls.
        """
        with patch.dict(os.environ, DOCLING_DEVICE='cpu', DOCLING_SERVE_ENG_LOC_NUM_WORKERS='2'), \
                patch.dict(sys.modules, {'docling_serve.app': SimpleNamespace(create_app=lambda: None)}):
            Admission = runpy.run_path('deployment/docling/bounded_app.py')['Admission']
            release = asyncio.Event()
            async def upstream(scope, receive, send):
                await release.wait()
            app = Admission(upstream)
        scope = {'type': 'http', 'method': 'POST', 'path': '/v1/chunk/hierarchical/file'}
        tasks = [asyncio.create_task(app(scope, AsyncMock(), AsyncMock())) for _ in range(2)]
        try:
            await asyncio.sleep(0)
            self.assertEqual(app.busy, 2)
            receive, send = AsyncMock(), AsyncMock()
            await app(scope, receive, send)
            receive.assert_not_called()
            self.assertEqual(send.call_args_list[0].args[0]['status'], 503)
            tasks[0].cancel()
            await asyncio.gather(tasks[0], return_exceptions=True)
            self.assertEqual(app.busy, 1)
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(app.busy, 0)
