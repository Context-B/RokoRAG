# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

import os
import psycopg

from app.core.config import settings
from app.dataservices.storage_source_service import (
    StorageSourceConflictError,
    StorageSourceNotFoundError,
    StorageSourcePersistenceError,
)


@dataclass(frozen=True, slots=True)
class DesiredNativeRoot:
    source_id: UUID
    display_name: str
    source_type: str
    locator_kind: str
    source_location: str
    auth_mode: str
    revision: int
    desired_active: bool
    watched_folder_count: int = 0

    def contract(self) -> dict[str, object]:
        return {
            "sourceId": str(self.source_id),
            "displayName": self.display_name,
            "provider": "LocalNtfs" if self.source_type == "local_ntfs" else "Smb",
            "locatorKind": {
                "local_path": "LocalPath",
                "unc_path": "UncPath",
                "mapped_drive": "MappedDrive",
            }[self.locator_kind],
            "configuredPath": self.source_location,
            "authenticationMode": "ServiceContext",
            "credentialId": None,
            "revision": self.revision,
            "desiredActive": self.desired_active,
        }


class NativeRootConfigurationService:
    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url or settings.database_url

    @staticmethod
    def snapshot(connection) -> dict[str, object]:
        revision = int(connection.execute(
            "SELECT revision FROM crawl.native_storage_configuration WHERE singleton"
        ).fetchone()[0])
        rows = connection.execute(
            """
            SELECT s.id, s.display_name, s.native_source_type,
                   s.native_locator_kind, s.source_location, s.auth_mode,
                   s.configuration_revision, s.desired_active, count(f.id)
            FROM crawl.storage_sources AS s
            LEFT JOIN crawl.folders AS f ON f.source_id = s.id
            WHERE s.source_type = 'native_agent' AND s.is_active
            GROUP BY s.id
            ORDER BY s.id
            """
        ).fetchall()
        roots = [NativeRootConfigurationService._root(row) for row in rows]
        return {"configurationRevision": revision,
                "sources": [root.contract() for root in roots]}

    def get_snapshot(self) -> dict[str, object]:
        try:
            with psycopg.connect(self.database_url) as connection:
                return self.snapshot(connection)
        except psycopg.Error as error:
            raise StorageSourcePersistenceError(
                "Unable to load watched-root configuration. Apply pending database migrations and retry."
            ) from error

    def list_roots(self) -> tuple[DesiredNativeRoot, ...]:
        try:
            with psycopg.connect(self.database_url) as connection:
                rows = connection.execute(
                    """
                    SELECT s.id, s.display_name, s.native_source_type,
                           s.native_locator_kind, s.source_location, s.auth_mode,
                           s.configuration_revision, s.desired_active, count(f.id)
                    FROM crawl.storage_sources AS s
                    LEFT JOIN crawl.folders AS f ON f.source_id=s.id
                    WHERE s.source_type='native_agent' AND s.is_active
                    GROUP BY s.id ORDER BY lower(s.display_name), s.id
                    """
                ).fetchall()
            return tuple(self._root(row) for row in rows)
        except psycopg.Error as error:
            raise StorageSourcePersistenceError("Unable to load watched roots.") from error

    def get_root(self, source_id: UUID) -> DesiredNativeRoot:
        roots = [root for root in self.list_roots() if root.source_id == source_id]
        if not roots:
            raise StorageSourceNotFoundError("The watched root was not found.")
        return roots[0]

    def create(self, *, display_name: str, source_type: str, source_location: str) -> DesiredNativeRoot:
        locator_kind = "mapped_drive" if source_type == "mapped_drive" else (
            "unc_path" if source_type == "smb" else "local_path")
        source_id = uuid4()
        try:
            with psycopg.connect(self.database_url) as connection:
                self._advance(connection)
                row = connection.execute(
                    """
                    INSERT INTO crawl.storage_sources
                        (id, display_name, source_type, runtime_path, source_location,
                         auth_mode, is_active, health_status, health_message,
                         native_source_type, native_locator_kind, desired_active,
                         configuration_revision)
                    VALUES (%s, %s, 'native_agent', %s, %s, 'service_context', true,
                            'unknown', 'Waiting for the Native Agent.', %s, %s, false, 1)
                    RETURNING id, display_name, native_source_type, native_locator_kind,
                              source_location, auth_mode, configuration_revision,
                              desired_active, 0
                    """,
                    (source_id, display_name, f"/data/rokorag/sources/native/{source_id}",
                     source_location, source_type, locator_kind),
                ).fetchone()
        except psycopg.errors.UniqueViolation as error:
            raise StorageSourceConflictError("That watched root is already configured.") from error
        except psycopg.Error as error:
            raise StorageSourcePersistenceError("Unable to save the watched root.") from error
        return self._root(row)

    @staticmethod
    def _guard_rebind(connection, source_id, source_location, source_type):
        """Protect backup and watch selections when Native cannot verify a proposed inactive source."""
        # Editing a source is only permitted while inactive. Native cannot verify a
        # proposed rebind then, so protect existing reservations from indirect moves.
        saved = connection.execute("SELECT source_id, windows_path FROM crawl.windows_export_configuration "
                                   "WHERE singleton FOR UPDATE").fetchone()
        if saved and saved[0]:
            changed = connection.execute("SELECT 1 FROM crawl.storage_sources WHERE id=%s AND "
                                         "(source_location IS DISTINCT FROM %s OR native_source_type IS DISTINCT FROM %s)",
                                         (source_id, source_location, source_type)).fetchone()
            watch = connection.execute("SELECT relative_path FROM crawl.folders WHERE source_id=%s LIMIT 1",
                                       (source_id,)).fetchone()
            if changed and (saved[0] == source_id or watch):
                role = f"{saved[1]} is the backup destination" if saved[0] == source_id else f"{watch[0]} is watched for indexing"
                raise StorageSourceConflictError(f"Native cannot verify a new path for this inactive source. {role}.")

    def update(self, source_id: UUID, *, expected_revision: int, display_name: str,
               source_type: str, source_location: str) -> DesiredNativeRoot:
        locator_kind = "mapped_drive" if source_type == "mapped_drive" else (
            "unc_path" if source_type == "smb" else "local_path")
        try:
            with psycopg.connect(self.database_url) as connection:
                self._advance(connection)
                if os.environ.get('ROKORAG_WINDOWS_EXPORTS') == '1':
                    self._guard_rebind(connection, source_id, source_location, source_type)
                row = connection.execute(
                    """
                    UPDATE crawl.storage_sources
                    SET display_name=%s, source_location=%s, native_source_type=%s,
                        native_locator_kind=%s, configuration_revision=configuration_revision+1,
                        health_status='unknown', health_message='Waiting for the Native Agent.',
                        updated_at=now()
                    WHERE id=%s AND source_type='native_agent' AND is_active
                      AND configuration_revision=%s AND NOT desired_active
                    RETURNING id, display_name, native_source_type, native_locator_kind,
                              source_location, auth_mode, configuration_revision,
                              desired_active, (SELECT count(*) FROM crawl.folders WHERE source_id=%s)
                    """,
                    (display_name, source_location, source_type, locator_kind,
                     source_id, expected_revision, source_id),
                ).fetchone()
                if row is None:
                    raise StorageSourceConflictError(
                        "The watched root changed or is active. Refresh and try again.")
        except StorageSourceConflictError:
            raise
        except psycopg.Error as error:
            raise StorageSourcePersistenceError("Unable to update the watched root.") from error
        return self._root(row)

    def set_desired_active(self, source_id: UUID, *, expected_revision: int,
                           active: bool) -> DesiredNativeRoot:
        try:
            with psycopg.connect(self.database_url) as connection:
                self._advance(connection)
                row = connection.execute(
                    """
                    UPDATE crawl.storage_sources
                    SET desired_active=%s, configuration_revision=configuration_revision+1,
                        health_status='unknown', health_message='Waiting for the Native Agent.',
                        updated_at=now()
                    WHERE id=%s AND source_type='native_agent' AND is_active
                      AND configuration_revision=%s
                    RETURNING id, display_name, native_source_type, native_locator_kind,
                              source_location, auth_mode, configuration_revision,
                              desired_active, (SELECT count(*) FROM crawl.folders WHERE source_id=%s)
                    """,
                    (active, source_id, expected_revision, source_id),
                ).fetchone()
                if row is None:
                    raise StorageSourceConflictError("The watched root changed. Refresh and try again.")
        except StorageSourceConflictError:
            raise
        except psycopg.Error as error:
            raise StorageSourcePersistenceError("Unable to change the watched root state.") from error
        return self._root(row)

    def promote_legacy_smb(self, source_id: UUID) -> DesiredNativeRoot:
        """Move a legacy Docker SMB record into the Native Agent contract in place."""
        try:
            with psycopg.connect(self.database_url) as connection:
                self._advance(connection)
                row = connection.execute(
                    """
                    UPDATE crawl.storage_sources
                    SET source_type='native_agent',
                        runtime_path='/data/rokorag/sources/native/' || id,
                        auth_mode='service_context', secret_reference=NULL,
                        native_source_type='smb', native_locator_kind='unc_path',
                        desired_active=true, configuration_revision=1,
                        health_status='unknown',
                        health_message='Waiting for the Native Agent.',
                        updated_at=now()
                    WHERE id=%s AND source_type='smb' AND is_active
                      AND source_location IS NOT NULL
                    RETURNING id, display_name, native_source_type,
                              native_locator_kind, source_location, auth_mode,
                              configuration_revision, desired_active,
                              (SELECT count(*) FROM crawl.folders WHERE source_id=%s)
                    """,
                    (source_id, source_id),
                ).fetchone()
                if row is None:
                    raise StorageSourceConflictError(
                        "Only an existing legacy SMB root can be reconnected through the Native Agent.")
        except StorageSourceConflictError:
            raise
        except psycopg.errors.UniqueViolation as error:
            raise StorageSourceConflictError(
                "That location is already configured as a Native watched root.") from error
        except psycopg.Error as error:
            raise StorageSourcePersistenceError(
                "Unable to move the watched root to the Native Agent.") from error
        return self._root(row)

    def remove(self, source_id: UUID, *, expected_revision: int) -> None:
        try:
            with psycopg.connect(self.database_url) as connection:
                count = int(connection.execute(
                    "SELECT count(*) FROM crawl.folders WHERE source_id=%s", (source_id,)
                ).fetchone()[0])
                if count:
                    raise StorageSourceConflictError(
                        "Remove this source's watched folders before removing the source.")
                self._advance(connection)
                result = connection.execute(
                    "DELETE FROM crawl.storage_sources WHERE id=%s AND source_type='native_agent' "
                    "AND configuration_revision=%s", (source_id, expected_revision))
                if result.rowcount != 1:
                    raise StorageSourceConflictError("The watched root changed. Refresh and try again.")
        except StorageSourceConflictError:
            raise
        except psycopg.Error as error:
            raise StorageSourcePersistenceError("Unable to remove the watched root.") from error

    @staticmethod
    def _advance(connection) -> int:
        return int(connection.execute(
            "UPDATE crawl.native_storage_configuration SET revision=revision+1 "
            "WHERE singleton RETURNING revision"
        ).fetchone()[0])

    @staticmethod
    def _root(row) -> DesiredNativeRoot:
        return DesiredNativeRoot(UUID(str(row[0])), str(row[1]), str(row[2]), str(row[3]),
                                 str(row[4]), str(row[5]), int(row[6]), bool(row[7]), int(row[8]))
