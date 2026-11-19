# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

from app.dataservices.crawl_scope_service import (
    CrawlFolder,
    CrawlScopeService,
)


class CrawlScopeServiceTests(unittest.TestCase):
    def test_database_rows_become_independent_folder_scopes(self) -> None:
        """
        GIVEN the crawl scope service case configured with first ID and second ID.
        WHEN service.get_scope() runs.
        THEN scope.source equals 'database' and scope.roots equals
          [f'/data/rokorag/sources/{source_id}/Legal'].
        """
        first_id = UUID("11111111-1111-1111-1111-111111111111")
        second_id = UUID("22222222-2222-2222-2222-222222222222")
        source_id = UUID("33333333-3333-3333-3333-333333333333")
        cursor = MagicMock()
        cursor.fetchall.return_value = [
            (
                first_id, "Legal", "Legal", True, "10", "20", "exclude",
                "*.tmp", source_id, "smb", f"/data/rokorag/sources/{source_id}",
            ),
            (
                first_id, "Legal", "Legal", True, "10", "20", "include",
                "*.pdf", source_id, "smb", f"/data/rokorag/sources/{source_id}",
            ),
            (
                second_id, "Legal/Archive", "Legal/Archive", False, "10", "30",
                None, None, source_id, "smb", f"/data/rokorag/sources/{source_id}",
            ),
        ]
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        connect = MagicMock()
        connect.return_value.__enter__.return_value = connection
        service = CrawlScopeService(
            "postgresql://unused",
            runtime_root="/data/rokorag",
        )

        with patch(
            "app.dataservices.crawl_scope_service.psycopg.connect", connect
        ):
            scope = service.get_scope()

        self.assertEqual(scope.source, "database")
        self.assertEqual(scope.roots, [f"/data/rokorag/sources/{source_id}/Legal"])
        self.assertEqual(len(scope.folders), 2)
        self.assertEqual(scope.folders[0].include_patterns, ("*.pdf",))
        self.assertEqual(scope.folders[0].exclude_patterns, ("*.tmp",))
        self.assertEqual(scope.folders[0].expected_device_id, "10")
        self.assertEqual(
            scope.folders[1].root_path,
            f"/data/rokorag/sources/{source_id}/Legal/Archive",
        )
        self.assertEqual(scope.folders[0].source_id, source_id)
        self.assertEqual(scope.folders[0].source_type, "smb")
        self.assertFalse(scope.folders[1].is_active)
        self.assertEqual(scope.folders[1].include_patterns, ("*",))

    def test_runtime_path_is_resolved_beneath_canonical_root(self) -> None:
        """
        GIVEN the crawl scope service fixtures used by this case.
        WHEN service._runtime_path() runs.
        THEN runtime path is resolved beneath canonical root.
        """
        service = CrawlScopeService(
            "postgresql://unused",
            runtime_root="/data/rokorag",
        )

        self.assertEqual(
            service._runtime_path("Finance/Reports"),
            "/data/rokorag/Finance/Reports",
        )

    def test_folder_snapshot_round_trips_through_json_representation(self) -> None:
        """
        GIVEN the crawl scope service case configured with original.
        WHEN CrawlFolder.from_dict() runs.
        THEN CrawlFolder.from_dict() equals original.
        """
        original = CrawlFolder(
            root_path="/data/legal",
            relative_path="legal",
            include_patterns=("*.pdf", "*.docx"),
            exclude_patterns=("**/draft/**",),
            folder_id=UUID("11111111-1111-1111-1111-111111111111"),
            configured_path=r"D:\Data\Legal",
            expected_device_id="10",
            expected_directory_id="20",
        )

        self.assertEqual(CrawlFolder.from_dict(original.to_dict()), original)

    def test_source_scope_contains_only_folders_from_that_source(self) -> None:
        """
        GIVEN the crawl scope service case configured with first source and second
          source.
        WHEN CrawlScopeService._select_folders() runs.
        THEN [folder.root_path for folder in selected] equals ['/one/a'].
        """
        first_source = UUID("11111111-1111-1111-1111-111111111111")
        second_source = UUID("22222222-2222-2222-2222-222222222222")
        folders = [
            CrawlFolder(root_path="/one/a", source_id=first_source),
            CrawlFolder(root_path="/two/a", source_id=second_source),
        ]

        selected = CrawlScopeService._select_folders(
            folders, source_id=first_source, folder_id=None
        )

        self.assertEqual([folder.root_path for folder in selected], ["/one/a"])

    def test_folder_scope_preserves_nested_folders_as_inactive_boundaries(self) -> None:
        """
        GIVEN the crawl scope service case configured with source ID and parent ID.
        WHEN CrawlScopeService._select_folders() runs.
        THEN folder scope preserves nested folders as inactive boundaries.
        """
        source_id = UUID("11111111-1111-1111-1111-111111111111")
        parent_id = UUID("22222222-2222-2222-2222-222222222222")
        child_id = UUID("33333333-3333-3333-3333-333333333333")
        sibling_id = UUID("44444444-4444-4444-4444-444444444444")
        folders = [
            CrawlFolder(
                root_path="/source/Finance",
                source_id=source_id,
                folder_id=parent_id,
                relative_path="Finance",
            ),
            CrawlFolder(
                root_path="/source/Finance/Payroll",
                source_id=source_id,
                folder_id=child_id,
                relative_path="Finance/Payroll",
            ),
            CrawlFolder(
                root_path="/source/Legal",
                source_id=source_id,
                folder_id=sibling_id,
                relative_path="Legal",
            ),
        ]

        selected = CrawlScopeService._select_folders(
            folders, source_id=None, folder_id=parent_id
        )

        self.assertEqual(
            [folder.folder_id for folder in selected], [parent_id, child_id]
        )
        self.assertTrue(selected[0].is_active)
        self.assertFalse(selected[1].is_active)


if __name__ == "__main__":
    unittest.main()
