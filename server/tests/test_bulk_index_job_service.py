# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

from app.dataservices.crawl_scope_service import CrawlFolder, CrawlScope
from app.schemas.indexing import BulkIndexJob, IndexMessage
from app.services.bulk_index_job_service import BulkIndexJobService
from app.services.native_file_service import source_path


class BulkIndexJobServiceTests(unittest.TestCase):
    def test_item_event_identity_is_stable_within_a_job_run(self) -> None:
        """
        GIVEN the bulk index job service case configured with job ID and scan ID.
        WHEN BulkIndexJobService._task() runs.
        THEN item event identity is stable within a job run.
        """
        job_id = UUID("11111111-1111-1111-1111-111111111111")
        scan_id = UUID("33333333-3333-3333-3333-333333333333")
        folder_id = UUID("22222222-2222-2222-2222-222222222222")
        first = BulkIndexJobService._task(job_id, 1, scan_id, "/data/document.txt", "update", folder_id, False)
        second = BulkIndexJobService._task(job_id, 1, scan_id, "/data/document.txt", "update", folder_id, False)
        resumed = BulkIndexJobService._task(job_id, 2, job_id, "/data/document.txt", "update", folder_id, False)

        self.assertEqual(first["message_id"], second["message_id"])
        self.assertNotEqual(first["message_id"], resumed["message_id"])
        self.assertEqual(first["operation"], "update")
        self.assertEqual(first["bulk_job_id"], str(job_id))
        self.assertEqual(first["bulk_run_number"], 1)
        self.assertNotIn("bulk_item_id", first)
        self.assertEqual(
            first["folder_id"], "22222222-2222-2222-2222-222222222222"
        )
        self.assertNotIn("completion_workflow_id", first)

    def test_preparation_preserves_scan_identity_and_orders_roots(self):
        """
        GIVEN the bulk index job service case configured with job ID and source ID.
        WHEN service.prepare_scan() runs.
        THEN preparation preserves scan identity and orders roots.
        """
        job_id = UUID("11111111-1111-1111-1111-111111111111")
        source_id = UUID("33333333-3333-3333-3333-333333333333")
        job = BulkIndexJob(job_id=job_id, workflow_id="scan", run_number=1,
                           mode="update", status="queued")
        scope = CrawlScope(roots=[], glob_patterns=["*"], folders=[
            CrawlFolder(root_path=source_path(str(source_id), path), source_id=source_id,
                        relative_path=path, source_type="native_agent", folder_id=UUID(identifier))
            for path, identifier in [
                ("Z", "22222222-2222-2222-2222-222222222222"),
                ("A", "44444444-4444-4444-4444-444444444444")]
        ])
        service = BulkIndexJobService("postgresql://unused")
        with (patch.object(service, "get", return_value=job),
              patch.object(service, "_load_scope", return_value=(scope, False)),
              patch.object(service, "_begin_discovery")):
            first = service.prepare_scan(job_id)
            second = service.prepare_scan(job_id)
        self.assertEqual(first["scan_id"], second["scan_id"])
        self.assertEqual([root["relative_path"] for root in first["roots"]], ["A", "Z"])


if __name__ == "__main__":
    unittest.main()
