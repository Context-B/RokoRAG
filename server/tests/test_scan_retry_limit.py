# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import asyncio
import json
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from app.workers import pipeline_worker as worker
from shared.indexing_config import validate_scan_settings


class ScanRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_exhausted_scan_is_failed_and_acked_before_next_request(self):
        """
        GIVEN the scan retry limit case configured with shutdown and IDs.
        WHEN asyncio.wait_for() runs.
        THEN exhausted scan is failed and acked before next request.
        """
        shutdown = asyncio.Event()
        ids = [str(uuid4()), str(uuid4())]
        messages=[]
        for identifier in ids:
            message=Mock(body=json.dumps({'job_id':identifier,'run_number':1}).encode(),message_id=identifier)
            message.ack=AsyncMock()
            messages.append(message)
        messages[-1].ack.side_effect=lambda: shutdown.set()
        async def deliveries():
            for message in messages: yield message
        iterator=AsyncMock()
        iterator.__aenter__.return_value=iterator
        iterator.__aiter__=lambda _: deliveries()
        channel=AsyncMock()
        channel.get_queue.return_value.iterator=Mock(return_value=iterator)
        channel.close_callbacks=Mock()
        connection=AsyncMock()
        connection.channel.return_value=channel
        jobs=Mock()
        async def scan(request,stop):
            if request['job_id']==ids[0]: raise ConnectionError('Native Agent unreachable')
        with patch.object(worker.aio_pika,'connect',AsyncMock(return_value=connection)), \
             patch.object(worker,'declare_queues',AsyncMock()), \
             patch.object(worker,'run_scan',AsyncMock(side_effect=scan)) as run, \
             patch.object(worker,'BulkIndexJobService',return_value=jobs), \
             patch.object(worker,'indexing_config',return_value={'scan_max_attempts':3}), \
             patch.object(worker.random,'uniform',return_value=0), \
             patch.object(worker.logger,'exception') as log:
            await asyncio.wait_for(worker.consume(worker.SCAN_QUEUE,shutdown),2)
        self.assertEqual(run.await_count,4)
        jobs.fail_scan.assert_called_once()
        self.assertIn('after 3 attempts',jobs.fail_scan.call_args.args[2])
        for message in messages: message.ack.assert_awaited_once()
        self.assertTrue(any('retry limit exceeded' in c.args[0] for c in log.call_args_list))

    async def test_failed_discovery_never_reconciles_deletions(self):
        """
        GIVEN the scan retry limit case configured with jobs.
        WHEN worker.run_scan() runs.
        THEN TimeoutError is raised and jobs.check_scan_deletes receives no calls.
        """
        jobs=Mock()
        jobs.get.return_value=Mock(run_number=1,status='queued')
        with patch.object(worker,'BulkIndexJobService',return_value=jobs), \
             patch.object(worker,'Publisher',return_value=AsyncMock()), \
             patch.object(worker,'run_corpus_scan',AsyncMock(side_effect=TimeoutError('Native scan stalled'))):
            with self.assertRaises(TimeoutError):
                await worker.run_scan({'job_id':str(uuid4()),'run_number':1},threading.Event())
        jobs.check_scan_deletes.assert_not_called()

    def test_scan_configuration_rejects_unbounded_or_invalid_limits(self):
        """
        GIVEN the scan retry limit fixtures used by this case.
        WHEN validate_scan_settings() runs.
        THEN scan configuration rejects unbounded or invalid limits.
        """
        self.assertEqual(validate_scan_settings({})['scan_max_attempts'],3)
        for key in ('scan_max_attempts','scan_response_timeout_seconds'):
            for value in (0,-1,True,'3',1.5):
                with self.assertRaises(ValueError): validate_scan_settings({key:value})
