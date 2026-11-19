# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

from jinja2 import Environment, FileSystemLoader, select_autoescape

from console.services.index_checker_service import (
    DEFAULT_PAGE_SIZE,
    IndexCheckerError,
    IndexCheckerService,
    IndexLookupResult,
    IndexedFileSummary,
)


def database_connector(
    *,
    total: int = 1,
    rows: list[tuple[object, ...]] | None = None,
) -> tuple[MagicMock, MagicMock]:
    cursor = MagicMock()
    cursor.fetchone.return_value = (total,)
    cursor.fetchall.return_value = rows or []
    cursor_context = MagicMock()
    cursor_context.__enter__.return_value = cursor
    connection = MagicMock()
    connection.cursor.return_value = cursor_context
    connection_context = MagicMock()
    connection_context.__enter__.return_value = connection
    connector = MagicMock(return_value=connection_context)
    return connector, cursor


class IndexCheckerServiceTests(unittest.TestCase):
    def test_filename_lookup_is_case_insensitive_and_paginated(self) -> None:
        """
        GIVEN the index checker case configured with now.
        WHEN service.search() runs.
        THEN filename lookup is case insensitive and paginated.
        """
        now = datetime.now(UTC)
        connector, cursor = database_connector(
            total=51,
            rows=[
                (
                    "document-id",
                    "/data/rokorag/Finance/Report.pdf",
                    "Report.pdf",
                    "Finance",
                    "indexed",
                    1234,
                    "application/pdf",
                    now,
                    now,
                )
            ],
        )
        service = IndexCheckerService(
            "postgresql://test",
            r"D:\Sources",
            "/data/rokorag",
            False,
            connector,
        )

        result = service.search("Report.pdf", page=2)

        self.assertEqual(result.lookup_kind, "filename")
        self.assertEqual(result.total, 51)
        self.assertEqual(result.first_item_number, 51)
        self.assertFalse(result.has_next_page)
        self.assertTrue(result.has_previous_page)
        self.assertEqual(result.items[0].folder_path, "Finance")
        count_query, count_params = cursor.execute.call_args_list[0].args
        select_query, select_params = cursor.execute.call_args_list[1].args
        self.assertIn("lower(document.file_name) = lower(%s)", count_query)
        self.assertNotIn("chunk_text", select_query)
        self.assertNotIn("embedding", select_query)
        self.assertEqual(count_params, ("Report.pdf",))
        self.assertEqual(select_params, ("Report.pdf", DEFAULT_PAGE_SIZE, 50))

    def test_windows_host_path_maps_to_canonical_runtime_path(self) -> None:
        """
        GIVEN the index checker fixtures used by this case.
        WHEN service.search() runs.
        THEN result.lookup_kind equals 'path' and result.normalized_query equals
          '/data/rokorag/Finance/Report.pdf'.
        """
        connector, cursor = database_connector(total=0)
        service = IndexCheckerService(
            "postgresql://test",
            r"D:\Sources",
            "/data/rokorag",
            False,
            connector,
        )

        result = service.search(r"d:\sources\Finance\Report.pdf")

        self.assertEqual(result.lookup_kind, "path")
        self.assertEqual(result.normalized_query, "/data/rokorag/Finance/Report.pdf")
        self.assertEqual(
            cursor.execute.call_args_list[0].args[1],
            ("/data/rokorag/Finance/Report.pdf",),
        )

    def test_runtime_path_remains_canonical(self) -> None:
        """
        GIVEN the index checker fixtures used by this case.
        WHEN service.search() runs.
        THEN runtime path remains canonical.
        """
        connector, _ = database_connector(total=0)
        service = IndexCheckerService(
            "postgresql://test",
            r"D:\Sources",
            "/data/rokorag",
            False,
            connector,
        )

        result = service.search("/data/rokorag/Finance/Report.pdf")

        self.assertEqual(result.normalized_query, "/data/rokorag/Finance/Report.pdf")

    def test_posix_host_path_maps_to_runtime_path(self) -> None:
        """
        GIVEN the index checker fixtures used by this case.
        WHEN service.search() runs.
        THEN result.normalized_query equals '/data/rokorag/Finance/Report.pdf'.
        """
        connector, _ = database_connector(total=0)
        service = IndexCheckerService(
            "postgresql://test",
            "/mnt/sources",
            "/data/rokorag",
            True,
            connector,
        )

        result = service.search("/mnt/sources/Finance/Report.pdf")

        self.assertEqual(result.normalized_query, "/data/rokorag/Finance/Report.pdf")

    def test_case_insensitive_posix_host_mapping_preserves_relative_path_case(self) -> None:
        """
        GIVEN the index checker fixtures used by this case.
        WHEN service.search() runs.
        THEN case insensitive posix host mapping preserves relative path case.
        """
        connector, _ = database_connector(total=0)
        service = IndexCheckerService(
            "postgresql://test",
            "/mnt/Sources",
            "/data/rokorag",
            False,
            connector,
        )

        result = service.search("/mnt/sources/Finance/Report.pdf")

        self.assertEqual(result.normalized_query, "/data/rokorag/Finance/Report.pdf")

    def test_case_sensitive_lookup_uses_exact_database_predicate(self) -> None:
        """
        GIVEN the index checker fixtures used by this case.
        WHEN database_connector() runs.
        THEN case sensitive lookup uses exact database predicate.
        """
        connector, cursor = database_connector(total=0)
        service = IndexCheckerService(
            "postgresql://test",
            "/mnt/sources",
            "/data/rokorag",
            True,
            connector,
        )

        service.search("Report.pdf")

        self.assertIn(
            "document.file_name = %s",
            cursor.execute.call_args_list[0].args[0],
        )
        self.assertNotIn("lower(", cursor.execute.call_args_list[0].args[0])

    def test_rejects_relative_and_out_of_root_paths(self) -> None:
        """
        GIVEN the index checker fixtures used by this case.
        WHEN database_connector() runs.
        THEN IndexCheckerError is raised.
        """
        connector, _ = database_connector(total=0)
        service = IndexCheckerService(
            "postgresql://test",
            r"D:\Sources",
            "/data/rokorag",
            False,
            connector,
        )

        for value in (
            "Finance/Report.pdf",
            r"D:\Other\Report.pdf",
            "/other/Report.pdf",
            "/data/rokorag",
        ):
            with self.subTest(value=value), self.assertRaises(IndexCheckerError):
                service.search(value)

    def test_rejects_blank_query_and_oversized_page(self) -> None:
        """
        GIVEN the index checker fixtures used by this case.
        WHEN database_connector() runs.
        THEN IndexCheckerError is raised.
        """
        connector, _ = database_connector(total=0)
        service = IndexCheckerService(
            "postgresql://test",
            "/mnt/sources",
            "/data/rokorag",
            True,
            connector,
        )

        with self.assertRaises(IndexCheckerError):
            service.search(" ")
        with self.assertRaises(IndexCheckerError):
            service.search("report.pdf", page_size=51)


class IndexCheckerTemplateTests(unittest.TestCase):
    def setUp(self) -> None:
        template_root = Path(__file__).parents[1] / "console" / "templates"
        self.environment = Environment(
            loader=FileSystemLoader(template_root),
            autoescape=select_autoescape(("html",)),
        )

    def test_results_show_metadata_without_content_or_vectors(self) -> None:
        """
        GIVEN the index checker fixtures used by this case.
        WHEN render() runs.
        THEN '1 matching indexed file' appears in rendered and
          '/data/rokorag/Finance/Report.pdf' appears in rendered.
        """
        result = IndexLookupResult(
            query="Report.pdf",
            normalized_query="Report.pdf",
            lookup_kind="filename",
            page=1,
            page_size=50,
            total=1,
            items=(
                IndexedFileSummary(
                    document_id="document-id",
                    file_path="/data/rokorag/Finance/Report.pdf",
                    file_name="Report.pdf",
                    folder_path="Finance",
                    status="indexed",
                    file_size=1234,
                    mime_type="application/pdf",
                    last_seen_at=None,
                    processed_at=None,
                ),
            ),
        )

        rendered = self.environment.get_template("admin/index_checker.html").render(
            query="Report.pdf",
            result=result,
            error="",
        )

        self.assertIn("1 matching indexed file", rendered)
        self.assertIn("/data/rokorag/Finance/Report.pdf", rendered)
        self.assertIn("application/pdf", rendered)
        self.assertNotIn("chunk_text", rendered)
        self.assertNotIn("embedding", rendered.lower())
        self.assertNotIn("document-id", rendered)

    def test_empty_result_explains_possible_non_indexed_states(self) -> None:
        """
        GIVEN the index checker fixtures used by this case.
        WHEN render() runs.
        THEN 'Not present in the index' appears in rendered and the expected text
          appears in rendered.
        """
        result = IndexLookupResult(
            query="missing.pdf",
            normalized_query="missing.pdf",
            lookup_kind="filename",
            page=1,
            page_size=50,
            total=0,
            items=(),
        )

        rendered = self.environment.get_template("admin/index_checker.html").render(
            query="missing.pdf",
            result=result,
            error="",
        )

        self.assertIn("Not present in the index", rendered)
        self.assertIn("absent, excluded, unsupported, awaiting processing", rendered)


if __name__ == "__main__":
    unittest.main()
