# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

import psycopg

from app.core.config import settings


class StorageSourceNotFoundError(LookupError):
    """Raised when a storage source is absent or disabled."""


class StorageSourceValidationError(ValueError):
    """Raised when a storage source cannot be safely registered."""

    def __init__(self, message: str, errors: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or {}


class StorageSourceConflictError(RuntimeError):
    """Raised when the same storage location is already registered."""


class StorageSourcePersistenceError(RuntimeError):
    """Raised when storage-source persistence is unavailable."""


@dataclass(frozen=True, slots=True)
class StorageSourceRecord:
    source_id: UUID
    display_name: str
    source_type: str
    runtime_path: str
    source_location: str | None
    auth_mode: str
    is_active: bool
    health_status: str
    health_message: str | None
    watched_folder_count: int


@dataclass(frozen=True, slots=True)
class StorageSourceInput:
    display_name: str
    source_type: str
    source_location: str
    auth_mode: str
    secret_reference: str | None = None


class StorageSourceService:
    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url or settings.database_url

    def list_sources(
        self, *, active_only: bool = True
    ) -> tuple[StorageSourceRecord, ...]:
        condition = "WHERE s.is_active" if active_only else ""
        with psycopg.connect(self.database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    SELECT s.id, s.display_name, s.source_type,
                           s.runtime_path, s.source_location, s.auth_mode,
                           s.is_active, s.health_status, s.health_message,
                           count(f.id)
                    FROM crawl.storage_sources AS s
                    LEFT JOIN crawl.folders AS f ON f.source_id = s.id
                    {condition}
                    GROUP BY s.id
                    ORDER BY lower(s.display_name), s.id
                    """
                )
                return tuple(self._record(row) for row in cursor.fetchall())

    def get_source(
        self,
        source_id: str | UUID,
        *,
        require_active: bool = True,
    ) -> StorageSourceRecord:
        with psycopg.connect(self.database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT s.id, s.display_name, s.source_type,
                           s.runtime_path, s.source_location, s.auth_mode,
                           s.is_active, s.health_status, s.health_message,
                           count(f.id)
                    FROM crawl.storage_sources AS s
                    LEFT JOIN crawl.folders AS f ON f.source_id = s.id
                    WHERE s.id = %s
                    GROUP BY s.id
                    """,
                    (source_id,),
                )
                row = cursor.fetchone()
        if row is None or (require_active and not bool(row[6])):
            raise StorageSourceNotFoundError("The storage source is unavailable.")
        return self._record(row)

    def create_source(self, values: StorageSourceInput) -> StorageSourceRecord:
        normalized = self._validate(values)
        source_id = uuid4()
        runtime_path = f"/data/rokorag/sources/{source_id}"
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO crawl.storage_sources (
                            id, display_name, source_type, runtime_path,
                            source_location, auth_mode, secret_reference,
                            health_status, health_message
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'unknown', %s)
                        RETURNING id, display_name, source_type,
                                  runtime_path, source_location, auth_mode,
                                  is_active, health_status, health_message, 0
                        """,
                        (
                            source_id,
                            normalized.display_name,
                            normalized.source_type,
                            runtime_path,
                            normalized.source_location,
                            normalized.auth_mode,
                            normalized.secret_reference,
                            "Waiting for the root to be mounted and verified.",
                        ),
                    )
                    row = cursor.fetchone()
        except psycopg.errors.UniqueViolation as error:
            raise StorageSourceConflictError(
                "That watched root is already registered."
            ) from error
        except psycopg.Error as error:
            raise StorageSourcePersistenceError(
                "Unable to save the watched root. Apply pending database migrations "
                "and try again."
            ) from error
        if row is None:
            raise RuntimeError("The watched root could not be saved.")
        return self._record(row)

    def remove_source(self, source_id: str | UUID) -> StorageSourceRecord:
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT id, display_name, source_type, runtime_path,
                               source_location, auth_mode, is_active,
                               health_status, health_message
                        FROM crawl.storage_sources
                        WHERE id = %s
                        FOR UPDATE
                        """,
                        (source_id,),
                    )
                    row = cursor.fetchone()
                    if row is None:
                        raise StorageSourceNotFoundError(
                            "The storage source was not found."
                        )
                    cursor.execute(
                        "SELECT count(*) FROM crawl.folders WHERE source_id = %s",
                        (source_id,),
                    )
                    folder_count = int(cursor.fetchone()[0])
                    if folder_count:
                        raise StorageSourceConflictError(
                            "Remove this source's watched folders before removing "
                            "the disconnected source."
                        )
                    cursor.execute(
                        "DELETE FROM crawl.storage_sources WHERE id = %s",
                        (source_id,),
                    )
        except (
            StorageSourceNotFoundError,
            StorageSourceConflictError,
        ):
            raise
        except psycopg.Error as error:
            raise StorageSourcePersistenceError(
                "Unable to remove the disconnected storage source."
            ) from error
        return self._record((*row, folder_count))

    @staticmethod
    def _validate(values: StorageSourceInput) -> StorageSourceInput:
        name = values.display_name.strip()
        source_type = values.source_type.strip().lower()
        location = values.source_location.strip().replace("\\", "/")
        auth_mode = values.auth_mode.strip().lower()
        secret_reference = (values.secret_reference or "").strip() or None
        errors: dict[str, str] = {}

        if not name:
            errors["display_name"] = "Enter a name for this watched root."
        if source_type not in {"smb", "nfs"}:
            errors["source_type"] = "Choose CIFS/SMB or NFS."
        if source_type == "smb":
            location = "//" + location.lstrip("/")
            parts = [part for part in location[2:].split("/") if part]
            if (
                len(parts) < 2
                or any(part in {".", ".."} for part in parts)
                or "@" in parts[0]
            ):
                errors["source_location"] = (
                    "Enter a CIFS root such as //server/share."
                )
            if auth_mode not in {"password", "kerberos"}:
                errors["auth_mode"] = (
                    "CIFS roots require password or Kerberos authentication."
                )
        elif source_type == "nfs":
            server, separator, export = location.partition(":")
            if not separator or not server or not export.startswith("/"):
                errors["source_location"] = (
                    "Enter an NFS root such as server:/export/path."
                )
            if auth_mode not in {"sec_sys", "kerberos"}:
                errors["auth_mode"] = (
                    "NFS roots require sec=sys or Kerberos authentication."
                )
        if auth_mode in {"password", "kerberos"} and not secret_reference:
            errors["secret_reference"] = (
                "Enter the reference for the storage credential; credentials are not stored here."
            )
        if errors:
            raise StorageSourceValidationError(
                "Correct the watched-root details and try again.", errors
            )
        return StorageSourceInput(
            display_name=name,
            source_type=source_type,
            source_location=location,
            auth_mode=auth_mode,
            secret_reference=secret_reference,
        )

    @staticmethod
    def _record(row: tuple[object, ...]) -> StorageSourceRecord:
        return StorageSourceRecord(
            source_id=UUID(str(row[0])),
            display_name=str(row[1]),
            source_type=str(row[2]),
            runtime_path=str(row[3]),
            source_location=str(row[4]) if row[4] else None,
            auth_mode=str(row[5]),
            is_active=bool(row[6]),
            health_status=str(row[7]),
            health_message=str(row[8]) if row[8] else None,
            watched_folder_count=int(row[9]),
        )
