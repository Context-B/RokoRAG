# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
import os
import time
import unittest
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

import psycopg


RUN_E2E = os.getenv("ROKORAG_RUN_E2E", "").lower() in {"1", "true", "yes"}


@unittest.skipUnless(RUN_E2E, "set ROKORAG_RUN_E2E=1 to run the Compose acceptance suite")
class DeletionReconciliationAcceptanceTests(unittest.TestCase):
    api_url = os.getenv("ROKORAG_E2E_API_URL", "http://localhost:18000").rstrip("/")
    database_url = os.getenv(
        "ROKORAG_E2E_DATABASE_URL",
        "postgresql://rokorag:rokorag@localhost:15432/rokorag",
    )
    container_crawl_root = os.getenv(
        "ROKORAG_E2E_CRAWL_CONTAINER_ROOT", "/data/rokorag/rokorag"
    ).rstrip("/")
    timeout_seconds = int(os.getenv("ROKORAG_E2E_TIMEOUT_SECONDS", "600"))

    def setUp(self) -> None:
        self.run_id = uuid4().hex
        self.missing_path = f"{self.container_crawl_root}/rokorag-e2e/{self.run_id}/missing.txt"
        self.outside_path = f"/outside-rokorag-scope/{self.run_id}/retained.txt"
        self.missing_document_id = self._insert_document_with_chunk(self.missing_path)
        self.outside_document_id = self._insert_document_with_chunk(self.outside_path)

    def tearDown(self) -> None:
        with psycopg.connect(self.database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM indexing.documents WHERE id = ANY(%s)",
                    ([self.missing_document_id, self.outside_document_id],),
                )

    def test_completed_full_scan_deletes_missing_document_and_cascades_chunks(self) -> None:
        """
        GIVEN the deletion reconciliation case configured with request and delete paths.
        WHEN cursor.execute() runs.
        THEN completed full scan deletes missing document and cascades chunks.
        """
        request = Request(
            f"{self.api_url}/indexing/update-index",
            data=b"",
            method="POST",
            headers={"Accept": "application/json"},
        )
        with urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))

        delete_paths = {
            message["file_path"]
            for message in payload["messages"]
            if message["operation"] == "delete"
        }
        self.assertIn(self.missing_path, delete_paths)
        self.assertNotIn(self.outside_path, delete_paths)
        self._wait_until_deleted(self.missing_document_id)

        with psycopg.connect(self.database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM indexing.document_chunks WHERE document_id = %s",
                    (self.missing_document_id,),
                )
                self.assertEqual(int(cursor.fetchone()[0]), 0)
                cursor.execute(
                    "SELECT count(*) FROM indexing.documents WHERE id = %s",
                    (self.outside_document_id,),
                )
                self.assertEqual(int(cursor.fetchone()[0]), 1)

    def _insert_document_with_chunk(self, file_path: str) -> UUID:
        with psycopg.connect(self.database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO indexing.documents (file_path, file_name, status)
                    VALUES (%s, %s, 'indexed')
                    RETURNING id
                    """,
                    (file_path, file_path.rsplit("/", 1)[-1]),
                )
                document_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO indexing.document_chunks (document_id, chunk_index, chunk_text)
                    VALUES (%s, 0, 'FIND-001 cascade evidence')
                    """,
                    (document_id,),
                )
        return document_id

    def _wait_until_deleted(self, document_id: UUID) -> None:
        deadline = time.monotonic() + self.timeout_seconds
        while time.monotonic() < deadline:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT count(*) FROM indexing.documents WHERE id = %s",
                        (document_id,),
                    )
                    if int(cursor.fetchone()[0]) == 0:
                        return
            time.sleep(1)
        self.fail(f"Timed out waiting for reconciled deletion of {document_id}")


if __name__ == "__main__":
    unittest.main()
