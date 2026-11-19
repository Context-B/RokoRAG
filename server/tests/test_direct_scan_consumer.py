# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import asyncio
import unittest
from uuid import uuid4

from app.services.scan_consumer import consume_scan


class MemoryStore:
    def __init__(self):
        self.saved = {"cursor": None, "count": 0, "complete": False}
        self.observed = set()
        self.traversed = False
        self.writer_gate = None
        self.fail_checkpoint = False

    async def state(self):
        return dict(self.saved)

    async def observe(self, records):
        if self.writer_gate:
            await self.writer_gate.wait()
        self.observed.update(record.event["file_path"] for record in records)

    async def checkpoint(self, record):
        if self.fail_checkpoint:
            raise RuntimeError("lost checkpoint response")
        self.saved.update(cursor=record.cursor, count=record.number)

    async def traversal_complete(self):
        self.traversed = True

    async def discovery_complete(self, count):
        assert self.traversed and self.saved["count"] == count
        self.saved["complete"] = True


def request():
    return {"job_id": str(uuid4()), "scan_id": str(uuid4()), "run_number": 1, "force_reindex": False}


def source_of(count):
    async def source(request, cursor):
        start = int(cursor["relative_path"]) + 1 if cursor else 0
        for number in range(start, count):
            yield {"root_index": 0, "relative_path": f"{number:05}"}, f"/data/{number:05}.txt", None
    return source


class DirectConsumerTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_retry_override_reaches_each_file_task(self):
        """
        GIVEN the direct scan consumer case configured with accepted.
        WHEN request() runs.
        THEN len() equals 3 and all() is true.
        """
        accepted=[]
        async def submit(client,event): accepted.append(event)
        payload={**request(),'retry_incomplete':True}
        await consume_scan(payload,None,MemoryStore(),source=source_of(3),submit=submit)
        self.assertEqual(len(accepted),3)
        self.assertTrue(all(event['retry_incomplete'] and not event['force_reindex'] for event in accepted))

    async def test_submissions_do_not_wait_for_observation_writer_or_processing(self):
        """
        GIVEN the direct scan consumer case configured with store and accepted.
        WHEN request() runs.
        THEN store.saved['complete'] is false and store.saved['count'] equals 0.
        """
        store = MemoryStore()
        store.writer_gate = asyncio.Event()
        accepted = []
        all_accepted = asyncio.Event()
        async def submit(client, event):
            accepted.append(event)
            if len(accepted) == 250:
                all_accepted.set()
        task = asyncio.create_task(consume_scan(request(), None, store, source=source_of(250), submit=submit))
        try:
            await asyncio.wait_for(all_accepted.wait(), 2)
            self.assertFalse(store.saved["complete"])
            self.assertEqual(store.saved["count"], 0)
            store.writer_gate.set()
            self.assertEqual(await asyncio.wait_for(task, 2), {"discovered": 250})
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_failed_checkpoint_replays_stable_message_ids(self):
        """
        GIVEN the direct scan consumer case configured with store and events.
        WHEN request() runs.
        THEN store.saved['complete'] is false and len() equals 150.
        """
        store = MemoryStore()
        store.fail_checkpoint = True
        events = {}
        attempts = []
        async def submit(client, event):
            attempts.append(event["message_id"])
            events[event["message_id"]] = event
        payload = request()
        with self.assertRaisesRegex(RuntimeError, "checkpoint"):
            await consume_scan(payload, None, store, source=source_of(150), submit=submit)
        self.assertFalse(store.saved["complete"])
        store.fail_checkpoint = False
        await consume_scan(payload, None, store, source=source_of(150), submit=submit)
        self.assertEqual(len(events), 150)
        self.assertGreater(len(attempts), 150)
        self.assertEqual(len(store.observed), 150)

    async def test_out_of_order_acceptances_never_skip_the_checkpoint_gap(self):
        """
        GIVEN the direct scan consumer case configured with store and first.
        WHEN request() runs.
        THEN store.saved['count'] equals 0 and store.saved['count'] equals 5.
        """
        store = MemoryStore()
        first = asyncio.Event()
        later = asyncio.Event()
        async def submit(client, event):
            if event["file_path"].endswith("00000.txt"):
                await first.wait()
            else:
                later.set()
        task = asyncio.create_task(consume_scan(request(), None, store, source=source_of(5), submit=submit))
        try:
            await asyncio.wait_for(later.wait(), 2)
            await asyncio.sleep(0.1)
            self.assertEqual(store.saved["count"], 0)
            first.set()
            await asyncio.wait_for(task, 2)
            self.assertEqual(store.saved["count"], 5)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_backpressure_bounds_records_and_cancellation_does_not_complete(self):
        """
        GIVEN the direct scan consumer case configured with store and seen.
        WHEN request() runs.
        THEN backpressure bounds records and cancellation does not complete.
        """
        store = MemoryStore()
        seen = []
        async def source(request, cursor):
            async for record in source_of(1000)(request, cursor):
                seen.append(record)
                yield record
        async def blocked(client, event):
            await asyncio.Event().wait()
        task = asyncio.create_task(consume_scan(request(), None, store, source=source, submit=blocked,
                                               concurrency=2, record_limit=10))
        await asyncio.sleep(0.1)
        self.assertLessEqual(len(seen), 11)  # At most one native record beyond the bounded buffer.
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(store.traversed)
        self.assertFalse(store.saved["complete"])

    async def test_abrupt_native_stream_does_not_mark_traversal_complete(self):
        """
        GIVEN the direct scan consumer case configured with store.
        WHEN request() runs.
        THEN abrupt native stream does not mark traversal complete.
        """
        store = MemoryStore()
        async def broken(request, cursor):
            async for record in source_of(2)(request, cursor):
                yield record
            raise RuntimeError("missing native completion")
        async def submit(client, event):
            pass
        with self.assertRaisesRegex(RuntimeError, "native completion"):
            await consume_scan(request(), None, store, source=broken, submit=submit)
        self.assertFalse(store.traversed)
        self.assertFalse(store.saved["complete"])

    async def test_byte_budget_also_bounds_a_blocked_observation_writer(self):
        """
        GIVEN the direct scan consumer case configured with store and produced.
        WHEN request() runs.
        THEN produced is at most 5 and store.saved['complete'] is false.
        """
        store = MemoryStore()
        store.writer_gate = asyncio.Event()
        produced = 0
        async def source(request, cursor):
            nonlocal produced
            for number in range(10000):
                produced += 1
                yield {"root_index": 0, "relative_path": str(number)}, "/" + "x" * 700 + str(number), None
        async def submit(client, event):
            pass
        task = asyncio.create_task(consume_scan(request(), None, store, source=source, submit=submit,
                                               byte_limit=4096, record_limit=1000))
        try:
            await asyncio.sleep(.15)
            self.assertLessEqual(produced, 5)
            self.assertFalse(store.saved["complete"])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_recovery_after_acceptance_or_observation_response_is_lost(self):
        """
        GIVEN the direct scan consumer fixtures used by this case.
        WHEN request() runs.
        THEN recovery after acceptance or observation response is lost.
        """
        for failure in ("acceptance", "observation"):
            with self.subTest(failure=failure):
                payload, store, accepted = request(), MemoryStore(), set()
                failed = False
                original = store.observe
                async def observe(records):
                    nonlocal failed
                    await original(records)
                    if failure == "observation" and not failed:
                        failed = True
                        raise RuntimeError("lost response")
                async def submit(client, event):
                    nonlocal failed
                    accepted.add(event["message_id"])
                    if failure == "acceptance" and not failed:
                        failed = True
                        raise RuntimeError("lost response")
                store.observe = observe
                with self.assertRaisesRegex(RuntimeError, "lost response"):
                    await consume_scan(payload, None, store, source=source_of(150), submit=submit)
                self.assertFalse(store.saved["complete"])
                await consume_scan(payload, None, store, source=source_of(150), submit=submit)
                self.assertEqual(len(accepted), 150)
                self.assertEqual(len(store.observed), 150)
                self.assertEqual(store.saved["count"], 150)
