# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.services.mount_identity_service import (
    MountIdentityError,
    MountIdentityService,
    normalize_relative_path,
)


class MountIdentityServiceTests(unittest.TestCase):
    def test_inspection_records_directory_identity_beneath_canonical_root(self) -> None:
        """
        GIVEN the mount identity service fixtures used by this case.
        WHEN MountIdentityService(root).inspect() runs.
        THEN inspection records directory identity beneath canonical root.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Finance"
            source.mkdir()

            identity = MountIdentityService(root).inspect("Finance")

            self.assertEqual(identity.relative_path, "Finance")
            self.assertEqual(Path(identity.runtime_path), source.resolve())
            self.assertTrue(identity.device_id)
            self.assertTrue(identity.directory_id)

    def test_source_root_can_be_inspected(self) -> None:
        """
        GIVEN the mount identity service fixtures used by this case.
        WHEN MountIdentityService(directory).inspect() runs.
        THEN identity.relative_path equals '.' and Path() equals
          Path(directory).resolve().
        """
        with tempfile.TemporaryDirectory() as directory:
            identity = MountIdentityService(directory).inspect('.')
            self.assertEqual(identity.relative_path, '.')
            self.assertEqual(Path(identity.runtime_path), Path(directory).resolve())
            self.assertTrue(identity.directory_id)

    def test_absolute_and_parent_paths_are_rejected(self) -> None:
        """
        GIVEN the mount identity service fixtures used by this case.
        WHEN normalize_relative_path() runs.
        THEN absolute and parent paths are rejected.
        """
        for value in ("", "../Finance", "/Finance", r"D:\Finance"):
            with self.subTest(value=value), self.assertRaises(MountIdentityError):
                normalize_relative_path(value)

    def test_same_scan_identity_mismatch_fails_closed(self) -> None:
        """
        GIVEN the mount identity service fixtures used by this case.
        WHEN service.verify() runs.
        THEN same scan identity mismatch fails closed.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Finance").mkdir()
            service = MountIdentityService(root)

            with self.assertRaisesRegex(
                MountIdentityError, "changed while the indexing inventory"
            ):
                service.verify("Finance", "wrong-device", "wrong-directory")

    def test_source_mount_identity_comes_from_exact_mount_boundary(self) -> None:
        """
        GIVEN the mount identity service fixtures used by this case.
        WHEN root.as_posix() runs.
        THEN identity equals f'1499|0:71|/|{root.as_posix()}|9p|source'.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            mountinfo = root / "mountinfo"
            mountinfo.write_text(
                f"1499 1487 0:71 / {root.as_posix()} ro - 9p source rw\n",
                encoding="utf-8",
            )

            identity = MountIdentityService(
                root, mountinfo_path=mountinfo
            ).source_mount_identity()

        self.assertEqual(identity, f"1499|0:71|/|{root.as_posix()}|9p|source")

    def test_source_mount_rejects_an_underlying_fallback_directory(self) -> None:
        """
        GIVEN the mount identity service fixtures used by this case.
        WHEN source_mount_identity() runs.
        THEN source mount rejects an underlying fallback directory.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            mountinfo = root / "mountinfo"
            mountinfo.write_text(
                "1499 1487 0:71 / /some/other/mount ro - 9p source rw\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(MountIdentityError, "not mounted"):
                MountIdentityService(
                    root, mountinfo_path=mountinfo
                ).source_mount_identity()

    def test_lists_only_top_level_available_folders(self) -> None:
        """
        GIVEN the mount identity service fixtures used by this case.
        WHEN list_available_folders() runs.
        THEN available equals ('Finance', 'finance-archive').
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Finance").mkdir()
            (root / "finance-archive").mkdir()
            (root / "readme.txt").write_text("not a folder", encoding="utf-8")

            available = MountIdentityService(root).list_available_folders()

        self.assertEqual(available, ("Finance", "finance-archive"))

    def test_lists_immediate_children_beneath_a_selected_folder(self) -> None:
        """
        GIVEN the mount identity service fixtures used by this case.
        WHEN list_available_folders() runs.
        THEN available equals ('Finance/Invoices', 'Finance/Reports').
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Finance" / "Reports" / "Annual").mkdir(parents=True)
            (root / "Finance" / "Invoices").mkdir()

            available = MountIdentityService(root).list_available_folders("Finance")

        self.assertEqual(available, ("Finance/Invoices", "Finance/Reports"))


if __name__ == "__main__":
    unittest.main()
