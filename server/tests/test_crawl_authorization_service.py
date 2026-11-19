# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from app.dataservices.crawl_scope_service import CrawlFolder, CrawlScope
from app.services.crawl_authorization_service import (
    CrawlAuthorizationError,
    CrawlAuthorizationService,
)


class CrawlAuthorizationServiceTests(unittest.TestCase):
    def test_authorizes_matching_file_using_current_folder_identity(self) -> None:
        """
        GIVEN the crawl authorization service fixtures used by this case.
        WHEN service.authorize() runs.
        THEN result equals folder and identity_service.inspect receives the expected
          call.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "scope"
            root.mkdir()
            file_path = root / "document.txt"
            file_path.write_text("text", encoding="utf-8")
            folder_id = uuid4()
            folder = CrawlFolder(
                root_path=str(root),
                relative_path="scope",
                folder_id=folder_id,
                include_patterns=("*.txt",),
                expected_device_id="43",
                expected_directory_id="100",
            )
            scope_service = Mock()
            scope_service.get_scope.return_value = CrawlScope(
                roots=[str(root)], glob_patterns=["*"], folders=[folder]
            )
            identity_service = Mock()
            service = CrawlAuthorizationService(scope_service, identity_service)

            result = service.authorize(folder_id, str(file_path))

            self.assertEqual(result, folder)
            identity_service.inspect.assert_called_once_with("scope")

    def test_nested_folder_cannot_be_claimed_by_parent(self) -> None:
        """
        GIVEN the crawl authorization service fixtures used by this case.
        WHEN str() runs.
        THEN nested folder cannot be claimed by parent.
        """
        with tempfile.TemporaryDirectory() as directory:
            parent_root = Path(directory) / "parent"
            child_root = parent_root / "child"
            child_root.mkdir(parents=True)
            file_path = child_root / "document.txt"
            parent_id = uuid4()
            child_id = uuid4()
            folders = [
                CrawlFolder(
                    root_path=str(parent_root),
                    relative_path="parent",
                    folder_id=parent_id,
                ),
                CrawlFolder(
                    root_path=str(child_root),
                    relative_path="parent/child",
                    folder_id=child_id,
                ),
            ]
            scope_service = Mock()
            scope_service.get_scope.return_value = CrawlScope(
                roots=[str(parent_root), str(child_root)],
                glob_patterns=["*"],
                folders=folders,
            )
            service = CrawlAuthorizationService(scope_service, Mock())

            with self.assertRaisesRegex(
                CrawlAuthorizationError, "more specific enrolled folder"
            ):
                service.authorize(parent_id, str(file_path))

    def test_rejects_file_excluded_by_database_rules(self) -> None:
        """
        GIVEN the crawl authorization service fixtures used by this case.
        WHEN str() runs.
        THEN the assertions verify rejects file excluded by database rules.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "scope"
            root.mkdir()
            file_path = root / "private.txt"
            folder_id = uuid4()
            folder = CrawlFolder(
                root_path=str(root),
                relative_path="scope",
                folder_id=folder_id,
                include_patterns=("*.txt",),
                exclude_patterns=("private*",),
            )
            scope_service = Mock()
            scope_service.get_scope.return_value = CrawlScope(
                roots=[str(root)], glob_patterns=["*"], folders=[folder]
            )
            service = CrawlAuthorizationService(scope_service, Mock())

            with self.assertRaisesRegex(CrawlAuthorizationError, "excluded"):
                service.authorize(folder_id, str(file_path))

    def test_rejects_reserved_legacy_sentinel(self) -> None:
        """
        GIVEN the crawl authorization service fixtures used by this case.
        WHEN str() runs.
        THEN the assertions verify rejects reserved legacy sentinel.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "scope"
            root.mkdir()
            sentinel = root / ".vfi-root"
            sentinel.write_text("legacy", encoding="utf-8")
            folder_id = uuid4()
            folder = CrawlFolder(
                root_path=str(root),
                relative_path="scope",
                folder_id=folder_id,
                include_patterns=("*",),
            )
            scope_service = Mock()
            scope_service.get_scope.return_value = CrawlScope(
                roots=[str(root)], glob_patterns=["*"], folders=[folder]
            )
            service = CrawlAuthorizationService(scope_service, Mock())

            with self.assertRaisesRegex(CrawlAuthorizationError, "reserved"):
                service.authorize(folder_id, str(sentinel))


if __name__ == "__main__":
    unittest.main()
