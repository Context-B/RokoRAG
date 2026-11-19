# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Integration regressions; run only against an isolated rokorag_bulk_stream_test_* DB."""
from __future__ import annotations

import pytest
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict

from app.dataservices.crawl_scope_service import CrawlFolder, CrawlScope
from app.schemas.indexing import IndexMessage
from app.services.bulk_index_job_service import BulkIndexJobService
from app.services.file_scanner import FullScanUnavailableError
from app.services.native_file_service import source_path


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get("BULK_STREAM_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class BulkStreamPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = os.environ["BULK_STREAM_TEST_DATABASE_URL"]
        if not conninfo_to_dict(cls.url).get("dbname", "").startswith("rokorag_bulk_stream_test_"):
            raise RuntimeError("Refusing to reset a database that is not an isolated stream test DB")
        with psycopg.connect(cls.url) as connection:
            connection.execute('CREATE EXTENSION IF NOT EXISTS vector')
            connection.execute(Path('deployment/sql/migrations/crawl/001_app_schema.sql').read_text().split('-- migrate:down')[0])
            from tests.index_version_fixtures import install_ai_schema
            install_ai_schema(connection)
            for migration in sorted(Path('deployment/sql/migrations/indexing').glob('*.sql')):
                connection.execute(migration.read_text().split('-- migrate:down')[0])

    def setUp(self):
        self.service = BulkIndexJobService(self.url)
        self.folder_id = uuid4()
        source_id = uuid4()
        self.root = source_path(str(source_id), "JigWeb")
        self.scope = CrawlScope(roots=[], glob_patterns=["*"], folders=[CrawlFolder(
            root_path=self.root, folder_id=self.folder_id, source_type="native_agent",
            source_id=source_id, relative_path="JigWeb",
        )])
        with psycopg.connect(self.url) as connection:
            connection.execute("INSERT INTO crawl.folders(id,folder_path,is_active) VALUES (%s,%s,true)",
                               (self.folder_id, self.root))
        self.job = self.service.create(self.scope, force_reindex=False)

    def insert_document(self, name):
        path = self.root + "/" + name
        with psycopg.connect(self.url) as connection:
            connection.execute("INSERT INTO indexing.documents(file_path, folder_id, file_name) VALUES (%s,%s,%s)",
                               (path, self.folder_id, name))
        return path

    def observe(self, prepared, path, complete=False):
        import asyncio
        import sys
        from app.services.scan_consumer import ScanStore, DiscoveredFile
        async def write():
            async with ScanStore(prepared, self.url) as store:
                record = DiscoveredFile(1, {"root_index": 0, "relative_path": path}, {"file_path": path}, 1)
                await store.observe([record])
                if complete:
                    await store.checkpoint(record)
                    await store.traversal_complete()
                    await store.discovery_complete(1)
        asyncio.run(write(), loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)

    def test_observed_pending_file_never_gets_an_absence_check(self):
        """
        GIVEN the bulk stream PostgreSQL case configured with found and missing.
        WHEN self.service.get() runs.
        THEN self.service.get(self.job.job_id).discovered equals 1 and
          self.service.get(self.job.job_id).completed equals 0.
        """
        found = self.insert_document("found.py")
        missing = self.insert_document("gone.py")
        still_exists = self.insert_document("excluded.py")
        events = []
        starter = Mock()
        starter.start_file_change.side_effect = lambda task: events.append(task)

        prepared = self.service.prepare_scan(self.job.job_id)
        self.observe(prepared, found, complete=True)
        self.assertEqual(self.service.get(self.job.job_id).discovered, 1)
        self.assertEqual(self.service.get(self.job.job_id).completed, 0)
        with (patch("shared.rabbitmq.TaskPublisher", return_value=starter),
              patch("app.services.native_file_service.NativeFileService.is_file",
                    side_effect=lambda path: path == still_exists) as is_file):
            self.service.check_scan_deletes({**prepared, "discovered": 1})
        self.assertEqual({call.args[0] for call in is_file.call_args_list}, {missing, still_exists})
        self.assertEqual([(task["operation"], task["file_path"]) for task in events], [("delete", missing)])
        self.assertEqual(self.service.get(self.job.job_id).queued, 2)

    def test_repeated_preparation_preserves_observation_window_and_counts(self):
        """
        GIVEN the bulk stream PostgreSQL case configured with prepared.
        WHEN self.service.prepare_scan() runs.
        THEN repeated preparation preserves observation window and counts.
        """
        prepared = self.service.prepare_scan(self.job.job_id)
        self.observe(prepared, "test.py")
        self.assertEqual(self.service.prepare_scan(self.job.job_id)["scan_id"], prepared["scan_id"])
        self.assertEqual(self.service.get(self.job.job_id).discovered, 1)
        with psycopg.connect(self.url) as connection:
            self.assertIsNone(connection.execute(
                "SELECT traversal_completed_at FROM indexing.bulk_index_jobs WHERE id=%s",
                (self.job.job_id,)).fetchone()[0])

    def test_direct_completion_receipts_are_idempotent_across_deliveries(self):
        """
        GIVEN the bulk stream PostgreSQL case configured with prepared and event.
        WHEN self.service.get_message_result() runs.
        THEN direct completion receipts are idempotent across deliveries.
        """
        prepared = self.service.prepare_scan(self.job.job_id)
        from uuid import UUID
        event = self.service._task(self.job.job_id, 1, UUID(prepared["scan_id"]), self.root + "/a.txt",
                                   "update", self.folder_id, False)
        result = {"status": "indexed", "file_path": event["file_path"]}
        self.service.record_message_result(event, result)
        self.service.record_message_result(event, result)
        self.assertEqual(self.service.get_message_result(event), result)
        self.assertEqual(self.service.get(self.job.job_id).completed, 1)
        newer = uuid4()
        self.service._begin_discovery(self.job.job_id, newer, 1)
        late = {**event, "message_id": str(uuid4())}
        self.service.record_message_result(late, result)
        self.assertEqual(self.service.get(self.job.job_id).completed, 0)

    def test_direct_delete_reconciliation_cannot_mark_an_incomplete_scan_complete(self):
        """
        GIVEN the bulk stream PostgreSQL case configured with prepared.
        WHEN self.service.get() runs.
        THEN direct delete reconciliation cannot mark an incomplete scan complete.
        """
        prepared = self.service.prepare_scan(self.job.job_id)
        with patch("shared.rabbitmq.TaskPublisher"):
            self.service.check_scan_deletes({**prepared, "direct_submission": True, "discovered": 0})
        job = self.service.get(self.job.job_id)
        self.assertIsNone(job.traversal_completed_at)
        self.assertIsNone(job.discovery_completed_at)
        self.assertEqual(job.status, "preparing")

    def test_receipt_before_reconciliation_finishes_job_only_after_consumer_drain(self):
        """
        GIVEN the bulk stream PostgreSQL case configured with prepared and path.
        WHEN self.service.get() runs.
        THEN self.service.get(self.job.job_id).status equals 'preparing' and
          self.service.get(self.job.job_id).status equals 'completed'.
        """
        from uuid import UUID
        prepared = self.service.prepare_scan(self.job.job_id)
        path = self.root + '/complete.txt'
        event = self.service._task(self.job.job_id, 1, UUID(prepared['scan_id']), path,
                                   'update', self.folder_id, False)
        self.service.record_message_result(event, {'status': 'indexed'})
        self.assertEqual(self.service.get(self.job.job_id).status, 'preparing')
        self.observe(prepared, path, complete=True)
        with patch('shared.rabbitmq.TaskPublisher'):
            self.service.check_scan_deletes({**prepared, 'discovered': 1})
        self.assertEqual(self.service.get(self.job.job_id).status, 'completed')
        self.service.record_message_result(event, {'status': 'indexed'})
        self.assertEqual(self.service.get(self.job.job_id).completed, 1)

    def test_cancelled_traversal_never_reconciles(self):
        """
        GIVEN the bulk stream PostgreSQL case configured with prepared.
        WHEN self.service.get() runs.
        THEN publisher.return_value.start_file_change receives no calls and job.status
          equals 'cancelled'.
        """
        prepared = self.service.prepare_scan(self.job.job_id)
        self.observe(prepared, self.root + '/pending.txt')
        self.service.cancel(self.job.job_id)
        with patch('shared.rabbitmq.TaskPublisher') as publisher:
            self.service.check_scan_deletes({**prepared, 'discovered': 1})
            publisher.return_value.start_file_change.assert_not_called()
        job = self.service.get(self.job.job_id)
        self.assertEqual(job.status, 'cancelled')
        self.assertIsNone(job.discovery_completed_at)


if __name__ == "__main__":
    unittest.main()
