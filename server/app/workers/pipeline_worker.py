# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""RabbitMQ consumers: one unfinished delivery per file queue or scan worker."""
import asyncio
import json
import logging
import os
import random
import signal
import threading
from uuid import UUID

import aio_pika

from shared.rabbitmq import Publisher, SCAN_QUEUE, FAILURE_QUEUE, broker_url, declare_queues, queue_count
from app.services.bulk_index_job_service import BulkIndexJobService
from app.services.file_runner import run_file, DeliveryLost, RetryBudget
from app.services.file_scanner import FullScanUnavailableError
from app.services.native_storage_service import NativeConfigurationPending
from app.services.scan_consumer import ScanCancelled
from app.services.corpus_reconciliation import run_corpus_scan
from shared.indexing_config import indexing_config

logger = logging.getLogger(__name__)


async def wait_for_file_retry(request, stop, shutdown, seconds):
    """Keep long parser backoffs responsive to cancellation and batch pauses."""
    if request.get('bulk_job_id'):
        return  # The runner observes the durable batch deadline and Resume epoch.
    while seconds > 0 and not shutdown.is_set() and not stop.is_set():
        interval = min(5, seconds)
        try:
            await asyncio.wait_for(shutdown.wait(), interval)
        except asyncio.TimeoutError:
            pass
        seconds -= interval


async def run_scan(request, stop):
    jobs = BulkIndexJobService()
    job_id = UUID(request['job_id'])
    job = await asyncio.to_thread(jobs.get, job_id)
    if job.run_number != request['run_number'] or job.status in {'completed', 'failed', 'cancelled'}:
        return
    if job.status == 'cancel_requested':
        await asyncio.to_thread(jobs.cancel, job_id)
        return
    if job.status == 'running':
        return  # Discovery/reconciliation already committed; receipts finish the job.
    try:
        prepared = await asyncio.to_thread(jobs.prepare_scan, job_id)
        def pulse():
            if stop.is_set():
                raise DeliveryLost('Scan delivery ended')
        async with Publisher() as publisher:
            await run_corpus_scan(prepared, jobs.database_url, publisher=publisher, heartbeat=pulse)
        if await asyncio.to_thread(jobs.control_status, job_id) == 'cancel_requested':
            await asyncio.to_thread(jobs.cancel, job_id)
    except ScanCancelled:
        await asyncio.to_thread(jobs.cancel, job_id)
    except FullScanUnavailableError as error:
        await asyncio.to_thread(jobs.fail, job_id, str(error))


async def consume(queue_name, shutdown):
    while not shutdown.is_set():
        connection = None
        stop = threading.Event()
        try:
            # Deliberately reconnect the whole delivery owner, not just its
            # channel: an old task must stop before this process consumes again.
            connection = await aio_pika.connect(broker_url(), heartbeat=30, timeout=15)
            channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
            await declare_queues(channel)
            await channel.set_qos(prefetch_count=1)
            channel.close_callbacks.add(lambda *_: stop.set())
            queue = await channel.get_queue(queue_name)
            async with queue.iterator() as deliveries:
                async for message in deliveries:
                    try:
                        request = json.loads(message.body)
                        if not isinstance(request, dict):
                            raise ValueError('Task must be an object')
                        required = {'job_id', 'run_number'} if queue_name == SCAN_QUEUE else {'message_id', 'file_path', 'operation'}
                        if not required <= request.keys():
                            raise ValueError('Missing task fields')
                        if queue_name == SCAN_QUEUE:
                            UUID(request['job_id'])
                            if type(request['run_number']) is not int or request['run_number'] < 1:
                                raise ValueError('Invalid scan run')
                        else:
                            UUID(request['message_id'])
                            if not isinstance(request['file_path'], str) or not request['file_path'].strip():
                                raise ValueError('Invalid file path')
                            if request['operation'] not in {'update', 'create', 'delete'}:
                                raise ValueError('Invalid file operation')
                            if request.get('bulk_job_id'):
                                UUID(request['bulk_job_id'])
                                UUID(request['bulk_scan_id'])
                                if type(request['bulk_run_number']) is not int or request['bulk_run_number'] < 1:
                                    raise ValueError('Invalid bulk run')
                    except (ValueError, TypeError, KeyError, AttributeError):
                        await channel.default_exchange.publish(aio_pika.Message(message.body,
                            delivery_mode=aio_pika.DeliveryMode.PERSISTENT), routing_key=FAILURE_QUEUE, mandatory=True)
                        await message.ack()
                        continue
                    delay = 2
                    scan_failures = 0
                    scan_max_attempts = indexing_config()['scan_max_attempts'] if queue_name == SCAN_QUEUE else 0
                    retry_budget = RetryBudget(request.get('file_path', 'scan'))
                    while True:
                        if stop.is_set() or shutdown.is_set():
                            raise DeliveryLost('Consumer stopped')
                        try:
                            if queue_name == SCAN_QUEUE:
                                await run_scan(request, stop)
                            else:
                                await asyncio.to_thread(run_file, request, stop, retry_budget)
                            if stop.is_set():
                                raise DeliveryLost('Consumer disconnected before acknowledgement')
                            await message.ack()
                            break
                        except DeliveryLost:
                            raise
                        except Exception as error:
                            if queue_name == SCAN_QUEUE and not isinstance(error, NativeConfigurationPending):
                                scan_failures += 1
                                if scan_failures >= scan_max_attempts:
                                    detail = f'Scan failed after {scan_failures} attempts: {type(error).__name__}: {error}'
                                    logger.exception('Scan %s retry limit exceeded: %s', request['job_id'], detail)
                                    await asyncio.to_thread(BulkIndexJobService().fail_scan,
                                        UUID(request['job_id']), request['run_number'], detail)
                                    await message.ack()
                                    break
                            logger.exception('Task %s waiting for retry (%s)', message.message_id, type(error).__name__)
                            # Scan traversal failures never unlock reconciliation;
                            # retry from the checkpoint within the scan attempt limit.
                            try:
                                if queue_name == SCAN_QUEUE:
                                    await asyncio.wait_for(shutdown.wait(), random.uniform(delay / 2, delay))
                                else:
                                    await wait_for_file_retry(request, stop, shutdown, retry_budget.backoff_seconds())
                            except asyncio.TimeoutError:
                                pass
                            delay = min(60, delay * 2)
        except asyncio.CancelledError:
            stop.set()
            raise
        except Exception:
            logger.exception('Consumer connection ended')
        finally:
            stop.set()
            if connection:
                await connection.close()
        if not shutdown.is_set():
            await asyncio.sleep(2)


async def main():
    logging.basicConfig(level=logging.INFO)
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, shutdown.set)
        except NotImplementedError:
            pass
    names = [SCAN_QUEUE] if os.environ.get('PIPELINE_ROLE') == 'scan' else (
        [f'rokorag.files.{i}' for i in range(queue_count())] if os.environ.get('PIPELINE_SLOT') == 'all' else
        [f"rokorag.files.{(int(os.environ.get('PIPELINE_SLOT', '1')) - 1) % queue_count()}"])
    tasks = [asyncio.create_task(consume(name, shutdown)) for name in names]
    if os.environ.get('PIPELINE_ROLE') == 'scan':
        from app.services.sync_schedule_service import run_scheduler
        tasks.append(asyncio.create_task(run_scheduler(shutdown)))
        tasks.append(asyncio.create_task(run_embedding_rebuilds(shutdown)))
        tasks.append(asyncio.create_task(run_search_indexes(shutdown)))
    print(f'Pipeline consumers ready: {", ".join(names)}', flush=True)
    await shutdown.wait()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def run_search_indexes(shutdown):
    from shared.search_indexes import SearchIndexes
    service = SearchIndexes(os.environ['DATABASE_URL'])
    while not shutdown.is_set():
        task = asyncio.create_task(asyncio.to_thread(service.tick))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            service.cancel()
            await task
            raise
        except Exception:
            logger.exception('Search index reconciliation failed')
        try:
            await asyncio.wait_for(shutdown.wait(), 10)
        except asyncio.TimeoutError:
            pass


async def run_embedding_rebuilds(shutdown):
    """Poll durable work; process at most one stored document per iteration."""
    from app.services.embedding_rebuild_service import EmbeddingRebuildService
    service = EmbeddingRebuildService()
    while not shutdown.is_set():
        try:
            worked = await asyncio.to_thread(service.work_once)
        except Exception:
            logger.exception('Embedding rebuild worker failed')
            worked = False
        if not worked:
            try:
                await asyncio.wait_for(shutdown.wait(), 5)
            except asyncio.TimeoutError:
                pass



if __name__ == '__main__':
    asyncio.run(main())
