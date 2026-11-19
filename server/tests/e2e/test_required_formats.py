# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
import os
import shutil
import time
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4

import psycopg


RUN_E2E = os.getenv("ROKORAG_RUN_E2E", "").lower() in {"1", "true", "yes"}


@unittest.skipUnless(RUN_E2E, "set ROKORAG_RUN_E2E=1 to run the Compose acceptance suite")
class RequiredFormatAcceptanceTests(unittest.TestCase):
    """Prove parsing, embedding, and pgvector persistence for required formats."""

    api_url = os.getenv("ROKORAG_E2E_API_URL", "http://localhost:18000").rstrip("/")
    database_url = os.getenv(
        "ROKORAG_E2E_DATABASE_URL",
        "postgresql://rokorag:rokorag@localhost:15432/rokorag",
    )
    host_crawl_root = Path(
        os.getenv("ROKORAG_E2E_CRAWL_HOST_ROOT", "D:/python/testdata/rokorag")
    )
    container_crawl_root = os.getenv(
        "ROKORAG_E2E_CRAWL_CONTAINER_ROOT", "/data/rokorag/rokorag"
    ).rstrip("/")
    timeout_seconds = int(os.getenv("ROKORAG_E2E_TIMEOUT_SECONDS", "600"))

    @classmethod
    def setUpClass(cls) -> None:
        cls.run_id = uuid4().hex
        cls.fixture_dir = cls.host_crawl_root / "rokorag-e2e" / cls.run_id
        cls.original_default = cls._get_default_profile_name()
        cls.profiles = cls._load_required_profiles()
        cls._assert_service_ready("/health")
        cls.fixture_dir.mkdir(parents=True, exist_ok=False)
        cls.markers = {}
        for route_type in cls.profiles:
            cls.markers[route_type] = cls._create_fixtures(
                cls.fixture_dir / route_type
            )

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            if getattr(cls, "original_default", None):
                cls._activate_profile(cls.original_default)
            paths = getattr(cls, "submitted_paths", [])
            if paths:
                with psycopg.connect(cls.database_url) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            "DELETE FROM indexing.documents WHERE file_path = ANY(%s)",
                            (paths,),
                        )
        finally:
            fixture_dir = getattr(cls, "fixture_dir", None)
            if fixture_dir:
                shutil.rmtree(fixture_dir, ignore_errors=True)
                try:
                    fixture_dir.parent.rmdir()
                except OSError:
                    pass

    def test_required_formats_through_all_configured_routes(self) -> None:
        """
        GIVEN the required formats fixtures used by this case.
        WHEN self._wait_for_persistence() runs.
        THEN required formats through all configured routes.
        """
        self.__class__.submitted_paths = []
        for route_type, profile in self.profiles.items():
            self._activate_profile(profile["profile_name"])
            route_paths = []
            for extension in self.markers[route_type]:
                route_paths.append(
                    f"{self.container_crawl_root}/rokorag-e2e/{self.run_id}/"
                    f"{route_type}/representative{extension}"
                )
            self.submitted_paths.extend(route_paths)
            self._submit_full_reindex()
            for extension, marker in self.markers[route_type].items():
                with self.subTest(route=route_type, format=extension):
                    container_path = (
                        f"{self.container_crawl_root}/rokorag-e2e/{self.run_id}/"
                        f"{route_type}/"
                        f"representative{extension}"
                    )
                    evidence = self._wait_for_persistence(container_path)
                    self.assertEqual(evidence["status"], "indexed")
                    self.assertGreater(evidence["chunk_count"], 0)
                    self.assertEqual(evidence["embedded_chunk_count"], evidence["chunk_count"])
                    self.assertEqual(evidence["vector_dimensions"], profile["vector_dimensions"])
                    self.assertIn(marker.lower(), evidence["combined_text"].lower())

    @classmethod
    def _create_fixtures(cls, directory: Path) -> dict[str, str]:
        from docx import Document
        from pptx import Presentation
        from reportlab.pdfgen.canvas import Canvas

        directory.mkdir(parents=True, exist_ok=False)
        markers = {
            ".txt": "ROKORAG TXT acceptance sentinel",
            ".pdf": "ROKORAG PDF acceptance sentinel",
            ".docx": "ROKORAG DOCX acceptance sentinel",
            ".pptx": "ROKORAG PPTX acceptance sentinel",
        }
        (directory / "representative.txt").write_text(
            f"{markers['.txt']}\nA representative plain-text indexing document.\n",
            encoding="utf-8",
        )

        pdf = Canvas(str(directory / "representative.pdf"))
        pdf.drawString(72, 720, markers[".pdf"])
        pdf.drawString(72, 700, "A representative PDF indexing document.")
        pdf.save()

        document = Document()
        document.add_heading(markers[".docx"], level=1)
        document.add_paragraph("A representative Word indexing document.")
        document.save(directory / "representative.docx")

        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = markers[".pptx"]
        slide.placeholders[1].text = "A representative PowerPoint indexing document."
        presentation.save(directory / "representative.pptx")
        return markers

    @classmethod
    def _assert_service_ready(cls, path: str) -> None:
        try:
            with urlopen(f"{cls.api_url}{path}", timeout=10) as response:
                if response.status != 200:
                    raise AssertionError(f"RokoRAG health returned HTTP {response.status}")
        except Exception as error:
            raise unittest.SkipTest(
                "The Compose application is not ready. Start the documented E2E topology."
            ) from error

    @classmethod
    def _get_default_profile_name(cls) -> str | None:
        with psycopg.connect(cls.database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT profile_name FROM ai.embedding_profiles "
                    "WHERE is_default AND is_active LIMIT 1"
                )
                row = cursor.fetchone()
        return str(row[0]) if row else None

    @classmethod
    def _load_required_profiles(cls) -> dict[str, dict[str, object]]:
        with psycopg.connect(cls.database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT profile_name, route_type, vector_dimensions
                    FROM ai.embedding_profiles
                    WHERE is_active
                      AND route_type IN ('local_fastembed', 'cloud_litellm')
                    ORDER BY route_type
                    """
                )
                rows = cursor.fetchall()
        profiles = {
            str(route): {
                "profile_name": str(name),
                "vector_dimensions": int(dimensions),
            }
            for name, route, dimensions in rows
        }
        missing = {"local_fastembed", "cloud_litellm"} - profiles.keys()
        if missing:
            raise unittest.SkipTest(
                f"Configure both embedding routes before running FIND-004; missing {sorted(missing)}"
            )
        return profiles

    @classmethod
    def _activate_profile(cls, profile_name: str) -> None:
        with psycopg.connect(cls.database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE ai.embedding_profiles SET is_default = false WHERE is_default"
                )
                cursor.execute(
                    "UPDATE ai.embedding_profiles SET is_default = true, updated_at = now() "
                    "WHERE profile_name = %s AND is_active",
                    (profile_name,),
                )
                if cursor.rowcount != 1:
                    raise AssertionError(f"Unable to activate embedding profile {profile_name}")

    @classmethod
    def _submit_full_reindex(cls) -> None:
        body = b"{}"
        request = Request(
            f"{cls.api_url}/indexing/reindex/full",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        with urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if payload.get("status") not in {"queued", "preparing", "running"}:
            raise AssertionError(f"Full re-index was not queued: {payload}")

    @classmethod
    def _wait_for_persistence(cls, file_path: str) -> dict[str, object]:
        deadline = time.monotonic() + cls.timeout_seconds
        last_status = "not-created"
        while time.monotonic() < deadline:
            with psycopg.connect(cls.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT document.status,
                               count(chunk.id),
                               count(chunk.embedding),
                               max(public.vector_dims(chunk.embedding)),
                               string_agg(chunk.chunk_text, E'\n' ORDER BY chunk.chunk_index)
                        FROM indexing.documents AS document
                        LEFT JOIN indexing.document_chunks AS chunk
                          ON chunk.document_id = document.id
                        WHERE document.file_path = %s
                        GROUP BY document.id, document.status
                        """,
                        (file_path,),
                    )
                    row = cursor.fetchone()
            if row:
                last_status = str(row[0])
                if last_status == "indexed":
                    return {
                        "status": last_status,
                        "chunk_count": int(row[1]),
                        "embedded_chunk_count": int(row[2]),
                        "vector_dimensions": int(row[3]),
                        "combined_text": str(row[4] or ""),
                    }
            time.sleep(2)
        raise AssertionError(
            f"Timed out waiting for {file_path}; last database status was {last_status}"
        )


if __name__ == "__main__":
    unittest.main()
