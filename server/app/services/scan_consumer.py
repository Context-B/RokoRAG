# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Bounded native-stream consumer. RabbitMQ owns all file execution queues."""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import json
import logging
import os
import time
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from app.core.config import settings
from app.services.bulk_index_job_service import BulkIndexJobService
from app.services.native_scan_stream import scan_files
from shared.rabbitmq import submit_file

logger = logging.getLogger(__name__)


class ScanCancelled(Exception):
    pass


class ScanStore:
    """Two reused connections: observations and scan lifecycle/checkpoints."""
    def __init__(self, request, database_url=None):
        self.request = request
        self.database_url = database_url or settings.database_url
        self.key = (UUID(request["job_id"]), UUID(request["scan_id"]))
        self.control_lock = asyncio.Lock()

    async def __aenter__(self):
        self.control = await psycopg.AsyncConnection.connect(self.database_url, autocommit=True)
        try:
            self.observations = await psycopg.AsyncConnection.connect(self.database_url, autocommit=True)
        except BaseException:
            await self.control.close()
            raise
        return self

    async def __aexit__(self, *args):
        await self.observations.close()
        await self.control.close()

    async def state(self):
        async with self.control_lock:
            cursor = await self.control.execute(
                "SELECT scan_checkpoint, checkpoint_count, discovery_completed_at, status "
                "FROM indexing.bulk_index_jobs WHERE id=%s AND scan_id=%s", self.key)
            row = await cursor.fetchone()
        if row is None:
            raise RuntimeError("Scan was replaced or removed")
        if row[3] not in {"preparing", "running"}:
            raise ScanCancelled("Scan is no longer active")
        return {"cursor": row[0], "count": row[1], "complete": row[2] is not None}

    async def observe(self, records):
        async with self.observations.transaction():
            await self.observations.execute(
                "UPDATE indexing.documents SET last_discovered_at=clock_timestamp() WHERE file_path=ANY(%s)",
                ([record.event["file_path"] for record in records],))
            await self.observations.execute(
                "UPDATE indexing.bulk_index_jobs SET discovered_count=GREATEST(discovered_count,%s), "
                "updated_at=now() WHERE id=%s AND scan_id=%s AND status='preparing'",
                (records[-1].number, *self.key))

    async def checkpoint(self, record):
        async with self.control_lock:
            await self.control.execute(
                "UPDATE indexing.bulk_index_jobs SET scan_checkpoint=%s, checkpoint_count=%s, "
                "upsert_count=GREATEST(upsert_count,%s), updated_at=now() "
                "WHERE id=%s AND scan_id=%s AND checkpoint_count<%s AND status='preparing'",
                (Jsonb(record.cursor), record.number, record.number, *self.key, record.number))

    async def traversal_complete(self):
        async with self.control_lock:
            await self.control.execute(
                "UPDATE indexing.bulk_index_jobs SET traversal_completed_at=COALESCE(traversal_completed_at,clock_timestamp()), "
                "updated_at=now() WHERE id=%s AND scan_id=%s AND status='preparing'", self.key)

    async def discovery_complete(self, count):
        async with self.control_lock:
            cursor = await self.control.execute(
                "UPDATE indexing.bulk_index_jobs SET discovery_completed_at=clock_timestamp(), "
                "discovered_count=%s, upsert_count=%s, updated_at=now() "
                "WHERE id=%s AND scan_id=%s AND status='preparing' "
                "AND traversal_completed_at IS NOT NULL AND checkpoint_count=%s", (count, count, *self.key, count))
            if cursor.rowcount != 1:
                raise ScanCancelled("Scan completion was superseded or cancelled")


@dataclass
class DiscoveredFile:
    number: int
    cursor: dict
    event: dict
    size: int
    accepted: bool = False
    observed: bool = False


async def consume_scan(request, client, store, *, source=scan_files, submit=submit_file,
                       heartbeat=lambda: None, concurrency=None, record_limit=None, byte_limit=None):
    """Checkpoint only the contiguous prefix accepted by RabbitMQ AND saved to SQL."""
    concurrency = concurrency or int(os.environ.get("SCAN_SUBMISSION_CONCURRENCY", "64"))
    record_limit = record_limit or int(os.environ.get("SCAN_BUFFER_RECORDS", "1000"))
    byte_limit = byte_limit or int(os.environ.get("SCAN_BUFFER_BYTES", str(4 * 1024 * 1024)))
    if min(concurrency, record_limit, byte_limit) < 1:
        raise ValueError("Scan consumer limits must be positive")
    state = await store.state()
    if state["complete"]:
        return {"discovered": state["count"]}
    started = time.monotonic()
    pending = deque()
    submit_queue, observation_queue = asyncio.Queue(), asyncio.Queue()
    room = asyncio.Condition()
    changed, done = asyncio.Event(), asyncio.Event()
    buffered_bytes = 0
    traversal_done = False
    count = state["count"]

    async def produce():
        nonlocal count, buffered_bytes, traversal_done
        stream = (source(request, state["cursor"], on_completed=store.traversal_complete)
                  if source is scan_files else source(request, state["cursor"]))
        async for cursor, path, folder_id in stream:
            event = BulkIndexJobService._task(UUID(request["job_id"]), request["run_number"],
                UUID(request["scan_id"]), path, "update", UUID(folder_id) if folder_id else None,
                request["force_reindex"])
            if request.get('retry_incomplete'):
                event['retry_incomplete']=True
            size = len(json.dumps({"event": event, "cursor": cursor}).encode())
            if size > byte_limit:
                raise ValueError("A discovered file exceeds SCAN_BUFFER_BYTES")
            async with room:
                await room.wait_for(lambda: len(pending) < record_limit and buffered_bytes + size <= byte_limit)
                count += 1
                record = DiscoveredFile(count, cursor, event, size)
                pending.append(record)
                buffered_bytes += size
                submit_queue.put_nowait(record)
                observation_queue.put_nowait(record)
        # The source yields normally only after native explicit completion.
        await store.traversal_complete()
        traversal_done = True
        for _ in range(concurrency):
            submit_queue.put_nowait(None)
        observation_queue.put_nowait(None)
        changed.set()

    async def enqueue():
        while (record := await submit_queue.get()) is not None:
            await submit(client, record.event)
            record.accepted = True
            changed.set()

    async def observe():
        batch = []
        deadline = 0.0
        while True:
            try:
                if batch:
                    record = await asyncio.wait_for(observation_queue.get(), max(0.001, deadline - time.monotonic()))
                else:
                    record = await observation_queue.get()
            except asyncio.TimeoutError:
                record = False
            if record is not None and record is not False:
                if not batch:
                    deadline = time.monotonic() + 0.25
                batch.append(record)
            if batch and (len(batch) >= 100 or record is None or record is False):
                await store.observe(batch)
                for item in batch:
                    item.observed = True
                batch = []
                changed.set()
            if record is None:
                return

    async def checkpoint():
        nonlocal buffered_bytes
        while True:
            await changed.wait()
            await asyncio.sleep(0.05)  # Coalesce acknowledgements without blocking submissions.
            changed.clear()
            prefix = []
            for record in pending:
                if not record.accepted or not record.observed:
                    break
                prefix.append(record)
            if prefix:
                await store.checkpoint(prefix[-1])
                async with room:
                    for record in prefix:
                        pending.popleft()
                        buffered_bytes -= record.size
                    room.notify_all()
            if traversal_done and not pending:
                await store.discovery_complete(count)
                done.set()
                return

    async def pulse():
        while not done.is_set():
            heartbeat()
            await store.state()  # Also observes database cancellation/supersession.
            try:
                await asyncio.wait_for(done.wait(), 5)
            except asyncio.TimeoutError:
                pass

    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(produce())
            for _ in range(concurrency):
                tasks.create_task(enqueue())
            tasks.create_task(observe())
            tasks.create_task(checkpoint())
            tasks.create_task(pulse())
    except ExceptionGroup as group:
        error = group.exceptions[0]
        while isinstance(error, ExceptionGroup):
            error = error.exceptions[0]
        raise error from group
    elapsed = time.monotonic() - started
    logger.info("scan_enqueued job_id=%s files=%s seconds=%.3f files_per_second=%.1f",
                request["job_id"], count - state["count"], elapsed, (count - state["count"]) / max(elapsed, 0.001))
    return {"discovered": count}
