# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

import psycopg

from app.dataservices.storage_source_service import (
    StorageSourceConflictError,
    StorageSourceInput,
    StorageSourcePersistenceError,
    StorageSourceRecord,
    StorageSourceService,
    StorageSourceValidationError,
)


class StorageSourceValidationTests(unittest.TestCase):
    def test_cifs_root_is_normalized_without_accepting_credentials(self) -> None:
        """
        GIVEN the storage source service fixtures used by this case.
        WHEN StorageSourceService._validate() runs.
        THEN cifs root is normalized without accepting credentials.
        """
        normalized = StorageSourceService._validate(
            StorageSourceInput(
                display_name=" Finance share ",
                source_type="smb",
                source_location=r"\\server\share",
                auth_mode="password",
                secret_reference="/run/secrets/finance",
            )
        )

        self.assertEqual(normalized.display_name, "Finance share")
        self.assertEqual(normalized.source_location, "//server/share")

        with self.assertRaises(StorageSourceValidationError):
            StorageSourceService._validate(
                StorageSourceInput(
                    display_name="Finance",
                    source_type="smb",
                    source_location="//user:password@server/share",
                    auth_mode="password",
                    secret_reference="secret-ref",
                )
            )

    def test_nfs_root_requires_export_and_compatible_authentication(self) -> None:
        """
        GIVEN the storage source service fixtures used by this case.
        WHEN StorageSourceService._validate() runs.
        THEN nfs root requires export and compatible authentication.
        """
        valid = StorageSourceService._validate(
            StorageSourceInput(
                display_name="Research",
                source_type="nfs",
                source_location="nas.example:/exports/research",
                auth_mode="sec_sys",
            )
        )
        self.assertEqual(valid.source_location, "nas.example:/exports/research")

        with self.assertRaises(StorageSourceValidationError) as raised:
            StorageSourceService._validate(
                StorageSourceInput(
                    display_name="Research",
                    source_type="nfs",
                    source_location="/exports/research",
                    auth_mode="password",
                )
            )
        self.assertIn("source_location", raised.exception.errors)
        self.assertIn("auth_mode", raised.exception.errors)

    def test_password_and_kerberos_modes_require_a_secret_reference(self) -> None:
        """
        GIVEN the storage source service fixtures used by this case.
        WHEN StorageSourceService._validate() runs.
        THEN StorageSourceValidationError is raised and 'secret_reference' appears in
          raised.exception.errors.
        """
        with self.assertRaises(StorageSourceValidationError) as raised:
            StorageSourceService._validate(
                StorageSourceInput(
                    display_name="Finance",
                    source_type="smb",
                    source_location="//server/share",
                    auth_mode="password",
                )
            )
        self.assertIn("secret_reference", raised.exception.errors)


class StorageSourcePersistenceTests(unittest.TestCase):
    @staticmethod
    def source_row(source_id: UUID) -> tuple[object, ...]:
        return (
            source_id,
            "Finance",
            "smb",
            f"/data/rokorag/sources/{source_id}",
            "//server/share",
            "password",
            True,
            "unknown",
            "Waiting for the root to be mounted and verified.",
        )

    def test_create_persists_non_secret_configuration_at_stable_runtime_path(self) -> None:
        """
        GIVEN the storage source service case configured with source ID and cursor.
        WHEN create_source() runs.
        THEN parameters[0] equals source_id and parameters[3] equals
          f'/data/rokorag/sources/{source_id}'.
        """
        source_id = UUID("11111111-1111-1111-1111-111111111111")
        cursor = MagicMock()
        cursor.fetchone.return_value = (
            source_id,
            "Finance",
            "smb",
            f"/data/rokorag/sources/{source_id}",
            "//server/share",
            "password",
            True,
            "unknown",
            "Waiting for the root to be mounted and verified.",
            0,
        )
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor

        with (
            patch(
                "app.dataservices.storage_source_service.psycopg.connect"
            ) as connect,
            patch(
                "app.dataservices.storage_source_service.uuid4",
                return_value=source_id,
            ),
        ):
            connect.return_value.__enter__.return_value = connection
            result = StorageSourceService("postgresql://unused").create_source(
                StorageSourceInput(
                    display_name="Finance",
                    source_type="smb",
                    source_location="//server/share",
                    auth_mode="password",
                    secret_reference="/run/secrets/finance",
                )
            )

        parameters = cursor.execute.call_args.args[1]
        self.assertEqual(parameters[0], source_id)
        self.assertEqual(parameters[3], f"/data/rokorag/sources/{source_id}")
        self.assertEqual(parameters[6], "/run/secrets/finance")
        self.assertEqual(result.source_id, source_id)

    def test_duplicate_source_has_actionable_conflict(self) -> None:
        """
        GIVEN the storage source service case configured with connection and cursor.
        WHEN create_source() runs.
        THEN duplicate source has actionable conflict.
        """
        connection = MagicMock()
        cursor = MagicMock()
        cursor.execute.side_effect = psycopg.errors.UniqueViolation()
        connection.cursor.return_value.__enter__.return_value = cursor

        with patch(
            "app.dataservices.storage_source_service.psycopg.connect"
        ) as connect:
            connect.return_value.__enter__.return_value = connection
            with self.assertRaises(StorageSourceConflictError):
                StorageSourceService("postgresql://unused").create_source(
                    StorageSourceInput(
                        display_name="Finance",
                        source_type="smb",
                        source_location="//server/share",
                        auth_mode="password",
                        secret_reference="secret-ref",
                    )
                )

    def test_database_failure_recommends_pending_migrations(self) -> None:
        """
        GIVEN the storage source service case configured with connection and cursor.
        WHEN psycopg.errors.NotNullViolation() runs.
        THEN the assertions verify database failure recommends pending migrations.
        """
        connection = MagicMock()
        cursor = MagicMock()
        cursor.execute.side_effect = psycopg.errors.NotNullViolation()
        connection.cursor.return_value.__enter__.return_value = cursor

        with patch(
            "app.dataservices.storage_source_service.psycopg.connect"
        ) as connect:
            connect.return_value.__enter__.return_value = connection
            with self.assertRaisesRegex(
                StorageSourcePersistenceError, "pending database migrations"
            ):
                StorageSourceService("postgresql://unused").create_source(
                    StorageSourceInput(
                        display_name="Finance",
                        source_type="smb",
                        source_location="//server/share",
                        auth_mode="password",
                        secret_reference="secret-ref",
                    )
                )

    def test_remove_deletes_a_source_without_watched_folders(self) -> None:
        """
        GIVEN the storage source service case configured with source ID and cursor.
        WHEN remove_source() runs.
        THEN remove deletes a source without watched folders.
        """
        source_id = UUID("11111111-1111-1111-1111-111111111111")
        cursor = MagicMock()
        cursor.fetchone.side_effect = [self.source_row(source_id), (0,)]
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor

        with patch(
            "app.dataservices.storage_source_service.psycopg.connect"
        ) as connect:
            connect.return_value.__enter__.return_value = connection
            removed = StorageSourceService("postgresql://unused").remove_source(
                source_id
            )

        self.assertIsInstance(removed, StorageSourceRecord)
        self.assertEqual(removed.source_id, source_id)
        self.assertIn("DELETE FROM crawl.storage_sources", cursor.execute.call_args.args[0])

    def test_remove_preserves_a_source_with_watched_folders(self) -> None:
        """
        GIVEN storage source service with watched folders.
        WHEN self.source_row() runs.
        THEN remove preserves a source with watched folders.
        """
        source_id = UUID("11111111-1111-1111-1111-111111111111")
        cursor = MagicMock()
        cursor.fetchone.side_effect = [self.source_row(source_id), (2,)]
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor

        with patch(
            "app.dataservices.storage_source_service.psycopg.connect"
        ) as connect:
            connect.return_value.__enter__.return_value = connection
            with self.assertRaisesRegex(
                StorageSourceConflictError, "watched folders"
            ):
                StorageSourceService("postgresql://unused").remove_source(source_id)

        self.assertNotIn(
            "DELETE FROM crawl.storage_sources",
            [call.args[0] for call in cursor.execute.call_args_list],
        )


if __name__ == "__main__":
    unittest.main()
