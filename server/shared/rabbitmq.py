# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Confirmed file/scan publication and fixed, durable RabbitMQ task queues."""
from __future__ import annotations

import asyncio
import hashlib
import json
import ntpath
import os
import posixpath

import aio_pika

SCAN_QUEUE = 'rokorag.scans'
FAILURE_QUEUE = 'rokorag.failures'


def queue_count():
    value = int(os.environ.get('PIPELINE_QUEUE_COUNT', '4'))
    if not 1 <= value <= 64:
        raise ValueError('PIPELINE_QUEUE_COUNT must be between 1 and 64')
    return value


def canonical_file_path(path):
    if ntpath.splitdrive(path)[0]:
        return ntpath.normcase(ntpath.normpath(path)).replace('\\', '/')
    return posixpath.normpath(path.replace('\\', '/'))


def file_queue(path):
    # Native paths contain their source UUID. Local paths preserve OS case rules.
    number = int.from_bytes(hashlib.sha256(canonical_file_path(path).encode()).digest()[:8], 'big')
    return f'rokorag.files.{number % queue_count()}'


def broker_url():
    return os.environ.get('RABBITMQ_URL', 'amqp://guest:guest@localhost:5672/')


async def declare_queues(channel):
    await channel.declare_queue(FAILURE_QUEUE, durable=True, arguments={'x-queue-type': 'quorum'})
    for name in [SCAN_QUEUE, *[f'rokorag.files.{i}' for i in range(queue_count())]]:
        await channel.declare_queue(name, durable=True, arguments={
            'x-queue-type': 'quorum', 'x-single-active-consumer': True,
            'x-delivery-limit': 50, 'x-overflow': 'reject-publish',
            'x-dead-letter-exchange': '', 'x-dead-letter-routing-key': FAILURE_QUEUE,
            'x-dead-letter-strategy': 'at-least-once',
        })


class Publisher:
    async def __aenter__(self):
        self.connection = await aio_pika.connect_robust(broker_url(), timeout=15)
        try:
            self.channel = await self.connection.channel(publisher_confirms=True, on_return_raises=True)
            await declare_queues(self.channel)
        except BaseException:
            await self.connection.close()
            raise
        return self

    async def __aexit__(self, *args):
        await self.connection.close()

    async def publish(self, queue, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        if len(body) > 64 * 1024:
            raise ValueError('Task exceeds the 64 KiB request limit')
        await self.channel.default_exchange.publish(aio_pika.Message(
            body, content_type='application/json', delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=str(payload.get('message_id') or payload['job_id']),
        ), routing_key=queue, mandatory=True, timeout=30)
        return queue

    async def file(self, event):
        event = dict(event)
        event['file_path'] = canonical_file_path(event['file_path'])
        return await self.publish(file_queue(event['file_path']), event)


async def submit_file(publisher, event):
    return await publisher.file(event)


class TaskPublisher:
    """Synchronous API adapter with one reused event loop and connection."""
    def __init__(self):
        self.runner = asyncio.Runner()
        self.publisher = None

    def _get(self):
        if self.publisher is None:
            self.publisher = self.runner.run(Publisher().__aenter__())
        return self.publisher

    def start_file_change(self, event):
        return self.runner.run(self._get().file(event))

    def start_bulk_index(self, job_id, run_number):
        return self.runner.run(self._get().publish(SCAN_QUEUE, {
            'job_id': str(job_id), 'run_number': run_number,
        }))

    def close(self):
        try:
            if self.publisher:
                self.runner.run(self.publisher.__aexit__())
        finally:
            self.runner.close()
