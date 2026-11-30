# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Manage watched-folder configuration for the Console.

WatchedFolderService reads and writes the crawl database and uses the indexing
API to discover storage sources and verify a selected folder before saving it.
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import hashlib
from dataclasses import dataclass, replace
from pathlib import PurePosixPath, PureWindowsPath
from typing import Callable
from uuid import UUID

import psycopg
from console.services import windows_export_service

from console.services.indexing_service import (
    AvailableFolder,
    IndexingService,
    IndexingServiceError,
    MountIdentityResult,
    StorageSourceResult,
)


MAX_PATTERNS_PER_TYPE = 100
MAX_PATTERN_LENGTH = 255


class WatchedFolderError(RuntimeError):
    """Raised when watched-folder configuration cannot be validated or persisted."""

    def __init__(self, message: str, errors: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or {}


@dataclass(frozen=True, slots=True)
class WatchedFolderInput:
    folder_path: str
    source_id: str = ""
    include_patterns: str = "*"
    exclude_patterns: str = ""
    is_active: bool = True
    sync_retry_policy: str = "every"
    sync_retry_hours: int = 24


@dataclass(frozen=True, slots=True)
class WatchedFolder:
    folder_id: str
    folder_path: str
    is_active: bool
    include_patterns: tuple[str, ...]
    exclude_patterns: tuple[str, ...]
    indexed_files: int
    source_id: str = ""
    source_name: str = "Local files"
    source_type: str = "local_bind"
    filesystem_device_id: str | None = None
    filesystem_directory_id: str | None = None
    parent_id: str | None = None
    depth: int = 0
    sync_retry_policy: str = "every"
    sync_retry_hours: int = 24

    @property
    def display_name(self) -> str:
        path_module = _path_module(self.folder_path)
        return path_module.basename(self.folder_path) or self.folder_path


@dataclass(frozen=True, slots=True)
class ExtensionCount:
    extension: str
    file_count: int


@dataclass(frozen=True, slots=True)
class AvailableSourceFolder:
    relative_path: str
    host_path: str

    @property
    def display_name(self) -> str:
        return PurePosixPath(self.relative_path).name

    @property
    def node_id(self) -> str:
        return hashlib.sha256(self.relative_path.encode()).hexdigest()[:16]


def _path_module(path: str):
    drive, _ = ntpath.splitdrive(path)
    if drive or "\\" in path:
        return ntpath
    return posixpath


def normalize_folder_path(value: str, host_root: str = "") -> str:
    supplied = value.strip()
    drive, _ = ntpath.splitdrive(supplied)
    if drive or supplied.startswith("\\\\"):
        if not host_root or _path_module(host_root) is not ntpath:
            raise _folder_path_error(
                "Enter a path beneath the configured source root."
            )
        normalized_value = ntpath.normpath(supplied)
        normalized_root = ntpath.normpath(host_root)
        try:
            if ntpath.commonpath(
                (ntpath.normcase(normalized_value), ntpath.normcase(normalized_root))
            ) != ntpath.normcase(normalized_root):
                raise _folder_path_error(
                    "The full path is outside the configured source root."
                )
            supplied = ntpath.relpath(normalized_value, normalized_root)
        except ValueError as error:
            raise _folder_path_error(
                "The full path is outside the configured source root."
            ) from error
    elif supplied.startswith("/") and host_root.startswith("/"):
        normalized_value = posixpath.normpath(supplied)
        normalized_root = posixpath.normpath(host_root)
        try:
            if posixpath.commonpath((normalized_value, normalized_root)) == normalized_root:
                supplied = posixpath.relpath(normalized_value, normalized_root)
        except ValueError:
            pass

    candidate = supplied.replace("\\", "/")
    if candidate.startswith("/") and not candidate.startswith("//"):
        candidate = candidate[1:]
    path = PurePosixPath(candidate)
    if (
        not candidate
        or "\x00" in candidate
        or path.is_absolute()
        or (path.parts and path.parts[0].endswith(":"))
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise _folder_path_error(
            "Enter . for the source root, or a folder within it. Parent traversal is not allowed."
        )
    return path.as_posix()


def _folder_path_error(message: str) -> WatchedFolderError:
    return WatchedFolderError(message, {"folder_path": message})


def parse_patterns(value: str, field_name: str) -> tuple[str, ...]:
    patterns: list[str] = []
    seen: set[str] = set()
    for raw_pattern in value.splitlines():
        pattern = raw_pattern.strip()
        if not pattern or pattern in seen:
            continue
        if "\x00" in pattern or len(pattern) > MAX_PATTERN_LENGTH:
            raise WatchedFolderError(
                "One or more glob patterns are invalid.",
                {
                    field_name: (
                        f"Patterns must be {MAX_PATTERN_LENGTH} characters or fewer "
                        "and cannot contain NUL characters."
                    )
                },
            )
        patterns.append(pattern)
        seen.add(pattern)
    if len(patterns) > MAX_PATTERNS_PER_TYPE:
        raise WatchedFolderError(
            "Too many glob patterns were supplied.",
            {field_name: f"Use no more than {MAX_PATTERNS_PER_TYPE} patterns."},
        )
    return tuple(patterns)


def _path_key(path: str) -> str:
    path_module = _path_module(path)
    normalized = path_module.normpath(path)
    return path_module.normcase(normalized) if path_module is ntpath else normalized


def _path_depth(path: str) -> int:
    if _path_module(path) is ntpath:
        return len(PureWindowsPath(path).parts)
    return len(PurePosixPath(path).parts)


def _is_strict_ancestor(parent: str, child: str) -> bool:
    if _path_module(parent) is not _path_module(child):
        return False
    path_module = _path_module(parent)
    parent_key = _path_key(parent)
    child_key = _path_key(child)
    if parent_key == child_key:
        return False
    if parent_key == "." and not path_module.isabs(child_key):
        return ".." not in PurePosixPath(child_key).parts
    try:
        return path_module.commonpath((parent_key, child_key)) == parent_key
    except ValueError:
        return False


def arrange_folder_hierarchy(folders: list[WatchedFolder]) -> list[WatchedFolder]:
    parents: dict[str, str | None] = {}
    by_id = {folder.folder_id: folder for folder in folders}
    for folder in folders:
        ancestors = [
            candidate
            for candidate in folders
            if candidate.source_id == folder.source_id
            and _is_strict_ancestor(candidate.folder_path, folder.folder_path)
        ]
        parent = max(ancestors, key=lambda item: _path_depth(item.folder_path), default=None)
        parents[folder.folder_id] = parent.folder_id if parent else None

    children: dict[str | None, list[WatchedFolder]] = {}
    for folder in folders:
        children.setdefault(parents[folder.folder_id], []).append(folder)
    for siblings in children.values():
        siblings.sort(key=lambda item: _path_key(item.folder_path))

    arranged: list[WatchedFolder] = []

    def append_children(parent_id: str | None, depth: int) -> None:
        for folder in children.get(parent_id, []):
            arranged.append(replace(folder, parent_id=parent_id, depth=depth))
            append_children(folder.folder_id, depth + 1)

    append_children(None, 0)
    if len(arranged) != len(by_id):
        raise WatchedFolderError("The watched-folder hierarchy could not be resolved.")
    return arranged


class WatchedFolderService:
    def __init__(
        self,
        database_url: str,
        identity_inspector: Callable[[str, str], MountIdentityResult] | None = None,
        host_root: str = "",
        folder_discoverer: (
            Callable[[str, str], tuple[AvailableFolder, ...]] | None
        ) = None,
        source_discoverer: Callable[[], tuple[StorageSourceResult, ...]] | None = None,
    ) -> None:
        self.database_url = database_url
        self.identity_inspector = identity_inspector
        self.host_root = host_root.strip()
        self.folder_discoverer = folder_discoverer
        self.source_discoverer = source_discoverer

    @classmethod
    def from_environment(cls) -> WatchedFolderService:
        indexing = IndexingService.from_environment()
        return cls(
            os.environ["DATABASE_URL"],
            indexing.inspect_mount,
            os.environ.get("CRAWL_HOST_ROOT", ""),
            indexing.available_folders,
            indexing.storage_sources,
        )

    @property
    def source_root_label(self) -> str:
        return self.host_root or "the source root configured by your administrator"

    def storage_sources(self) -> tuple[StorageSourceResult, ...]:
        if self.source_discoverer is None:
            return ()
        try:
            sources = self.source_discoverer()
            return tuple(
                replace(source, source_location=self.host_root)
                if source.source_type == "local_bind" and self.host_root
                else source
                for source in sources
            )
        except IndexingServiceError as error:
            raise WatchedFolderError(f"RokoRAG cannot load storage sources. {error}") from error

    def available_source_folders(
        self, source_id: str, parent_path: str = ""
    ) -> tuple[AvailableSourceFolder, ...]:
        if self.folder_discoverer is None:
            return ()
        try:
            folders = self.folder_discoverer(source_id, parent_path)
        except IndexingServiceError as error:
            raise WatchedFolderError(
                "RokoRAG cannot currently inspect the configured source root."
            ) from error
        source = next(
            (item for item in self.storage_sources() if item.source_id == source_id),
            None,
        )
        return tuple(
            AvailableSourceFolder(
                relative_path=str(folder.relative_path),
                host_path=(
                    self._host_path(str(folder.relative_path))
                    if source is not None and source.source_type == "local_bind"
                    else f"{source.display_name if source else 'source'}:/{folder.relative_path}"
                ),
            )
            for folder in folders
        )

    def list_folders(self, source_id: str = "") -> list[WatchedFolder]:
        requested_source_id = source_id
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT f.id, f.source_id, s.display_name, "
                        "s.source_type, COALESCE(f.relative_path, f.folder_path), "
                        "f.is_active, f.filesystem_device_id, f.filesystem_directory_id, f.sync_retry_policy, f.sync_retry_hours "
                        "FROM crawl.folders AS f "
                        "JOIN crawl.storage_sources AS s ON s.id = f.source_id "
                        "ORDER BY lower(s.display_name), COALESCE(f.relative_path, f.folder_path)"
                    )
                    folder_rows = cursor.fetchall()
                    cursor.execute(
                        "SELECT folder_id, pattern_type, pattern "
                        "FROM crawl.file_patterns WHERE enabled "
                        "ORDER BY folder_id, pattern_type, pattern"
                    )
                    pattern_rows = cursor.fetchall()
                    cursor.execute(
                        "SELECT folder_id, count(*) FROM indexing.documents "
                        "WHERE folder_id IS NOT NULL AND status = 'indexed' "
                        "GROUP BY folder_id"
                    )
                    count_rows = cursor.fetchall()
        except psycopg.Error as error:
            raise WatchedFolderError("Unable to load watched folders.") from error

        patterns: dict[str, dict[str, list[str]]] = {}
        for folder_id, pattern_type, pattern in pattern_rows:
            bucket = patterns.setdefault(str(folder_id), {"include": [], "exclude": []})
            bucket[str(pattern_type)].append(str(pattern))
        counts = {str(folder_id): int(count) for folder_id, count in count_rows}
        folders = []
        for (
            folder_id,
            row_source_id,
            source_name,
            source_type,
            folder_path,
            is_active,
            device_id,
            directory_id,
            retry_policy,
            retry_hours,
        ) in folder_rows:
            identifier = str(folder_id)
            rules = patterns.get(identifier, {"include": [], "exclude": []})
            folders.append(
                WatchedFolder(
                    folder_id=identifier,
                    source_id=str(row_source_id),
                    source_name=str(source_name),
                    source_type=str(source_type),
                    folder_path=str(folder_path),
                    is_active=bool(is_active),
                    include_patterns=tuple(rules["include"]),
                    exclude_patterns=tuple(rules["exclude"]),
                    indexed_files=counts.get(identifier, 0),
                    filesystem_device_id=str(device_id) if device_id else None,
                    filesystem_directory_id=str(directory_id) if directory_id else None,
                    sync_retry_policy=retry_policy, sync_retry_hours=int(retry_hours),
                )
            )
        arranged = arrange_folder_hierarchy(folders)
        if requested_source_id:
            return [
                folder
                for folder in arranged
                if folder.source_id == requested_source_id
            ]
        return arranged

    def get_folder(self, folder_id: str | UUID) -> WatchedFolder:
        identifier = str(folder_id)
        folder = next(
            (item for item in self.list_folders() if item.folder_id == identifier),
            None,
        )
        if folder is None:
            raise WatchedFolderError("The watched folder no longer exists.")
        return folder

    def extension_counts(self, folder_id: str | UUID) -> list[ExtensionCount]:
        query = r"""
            SELECT
                COALESCE(
                    NULLIF(lower(substring(file_name FROM '\.[^./\\]+$')), ''),
                    '(no extension)'
                ) AS extension,
                count(*)
            FROM indexing.documents
            WHERE folder_id = %s
              AND status = 'indexed'
            GROUP BY extension
            ORDER BY count(*) DESC, extension
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(query, (folder_id,))
                    return [
                        ExtensionCount(extension=str(extension), file_count=int(count))
                        for extension, count in cursor.fetchall()
                    ]
        except psycopg.Error as error:
            raise WatchedFolderError("Unable to load the folder's file totals.") from error

    def _check_backup(self, cursor, source_id, relative_path):
        """Reserve this watch under the same transaction lock as Windows destination changes."""
        if windows_export_service.windows_runtime():
            try:
                windows_export_service.check_watch(cursor, windows_export_service.resolve_folder, source_id, relative_path)
            except ValueError as error:
                raise WatchedFolderError(str(error), {"folder_path": str(error)}) from error

    def create_folder(self, values: WatchedFolderInput) -> WatchedFolder:
        normalized, includes, excludes = self._validated(values)
        self._ensure_source_available(values.source_id)
        self._ensure_path_available(values.source_id, normalized)
        identity = self._inspect_identity(values.source_id, normalized)
        normalized = identity.relative_path
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    self._check_backup(cursor, values.source_id, normalized)
                    cursor.execute(
                        "INSERT INTO crawl.folders (source_id, folder_path, relative_path, is_active, "
                        "filesystem_device_id, filesystem_directory_id, identity_recorded_at, sync_retry_policy, sync_retry_hours) "
                        "VALUES (%s, %s, %s, %s, %s, %s, now(), %s, %s) RETURNING id",
                        (
                            values.source_id,
                            normalized,
                            normalized,
                            values.is_active,
                            identity.device_id,
                            identity.directory_id,
                            values.sync_retry_policy, int(values.sync_retry_hours),
                        ),
                    )
                    folder_id = str(cursor.fetchone()[0])
                    self._replace_patterns(cursor, folder_id, includes, excludes)
        except psycopg.errors.UniqueViolation as error:
            raise WatchedFolderError(
                "That watched folder already exists.",
                {"folder_path": "Enter a folder that is not already configured."},
            ) from error
        except psycopg.Error as error:
            raise WatchedFolderError("Unable to save the watched folder.") from error
        return self.get_folder(folder_id)

    def update_folder(
        self, folder_id: str | UUID, values: WatchedFolderInput
    ) -> WatchedFolder:
        normalized, includes, excludes = self._validated(values)
        self._ensure_source_available(values.source_id)
        self._ensure_path_available(
            values.source_id, normalized, excluding=str(folder_id)
        )
        existing = self.get_folder(folder_id)
        if (
            not values.is_active
            and normalized == existing.folder_path
            and values.source_id == existing.source_id
        ):
            identity = MountIdentityResult(
                relative_path=normalized,
                runtime_path="",
                device_id=existing.filesystem_device_id,  # type: ignore[arg-type]
                directory_id=existing.filesystem_directory_id,  # type: ignore[arg-type]
            )
        else:
            identity = self._inspect_identity(values.source_id, normalized)
            normalized = identity.relative_path
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    self._check_backup(cursor, values.source_id, normalized)
                    cursor.execute(
                        "UPDATE crawl.folders SET source_id = %s, folder_path = %s, relative_path = %s, "
                        "is_active = %s, filesystem_device_id = %s, "
                        "filesystem_directory_id = %s, identity_recorded_at = now(), "
                        "sync_retry_policy=%s, sync_retry_hours=%s, updated_at = now() WHERE id = %s RETURNING id",
                        (
                            values.source_id,
                            normalized,
                            normalized,
                            values.is_active,
                            identity.device_id,
                            identity.directory_id,
                            values.sync_retry_policy, int(values.sync_retry_hours),
                            folder_id,
                        ),
                    )
                    if cursor.fetchone() is None:
                        raise WatchedFolderError("The watched folder no longer exists.")
                    self._replace_patterns(cursor, str(folder_id), includes, excludes)
        except WatchedFolderError:
            raise
        except psycopg.errors.UniqueViolation as error:
            raise WatchedFolderError(
                "That watched folder already exists.",
                {"folder_path": "Enter a folder that is not already configured."},
            ) from error
        except psycopg.Error as error:
            raise WatchedFolderError("Unable to update the watched folder.") from error
        return self.get_folder(folder_id)

    def delete_folder(self, folder_id: str | UUID) -> str:
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM crawl.folders WHERE id = %s RETURNING folder_path",
                        (folder_id,),
                    )
                    row = cursor.fetchone()
        except psycopg.Error as error:
            raise WatchedFolderError("Unable to remove the watched folder.") from error
        if row is None:
            raise WatchedFolderError("The watched folder no longer exists.")
        return str(row[0])

    def _validated(
        self,
        values: WatchedFolderInput,
    ) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
        if values.sync_retry_policy not in {'every','cooldown','manual'}:
            raise WatchedFolderError('Choose a valid retry policy.', {'sync_retry_policy':'Choose a retry policy.'})
        try:
            if not 1 <= int(values.sync_retry_hours) <= 8760:
                raise ValueError()
        except (TypeError,ValueError):
            raise WatchedFolderError('Enter a cooldown from 1 to 8760 hours.', {'sync_retry_hours':'Enter 1–8760 hours.'}) from None
        source = next((s for s in self.storage_sources() if s.source_id == values.source_id), None)
        host_root = source.source_location if source is not None and source.is_native else self.host_root
        normalized = normalize_folder_path(values.folder_path, host_root or '')
        includes = parse_patterns(values.include_patterns, "include_patterns")
        excludes = parse_patterns(values.exclude_patterns, "exclude_patterns")
        if not includes:
            raise WatchedFolderError(
                "Add at least one include pattern.",
                {"include_patterns": "At least one include pattern is required."},
            )
        return normalized, includes, excludes

    def _ensure_source_available(self, source_id: str) -> None:
        if not source_id:
            raise WatchedFolderError(
                "Choose a storage source.",
                {"source_id": "A storage source is required."},
            )
        if not any(source.source_id == source_id for source in self.storage_sources()):
            raise WatchedFolderError(
                "The selected storage source is unavailable.",
                {"source_id": "Choose an active storage source."},
            )

    def _ensure_path_available(
        self, source_id: str, folder_path: str, excluding: str = ""
    ) -> None:
        key = _path_key(folder_path)
        if any(
            folder.folder_id != excluding
            and folder.source_id == source_id
            and _path_key(folder.folder_path) == key
            for folder in self.list_folders()
        ):
            raise WatchedFolderError(
                "That watched folder already exists.",
                {"folder_path": "Enter a folder that is not already configured."},
            )

    def _inspect_identity(
        self, source_id: str, relative_path: str
    ) -> MountIdentityResult:
        if self.identity_inspector is None:
            raise WatchedFolderError(
                "Filesystem identity inspection is not configured.",
                {"folder_path": "The RokoRAG mount-inspection service is unavailable."},
            )
        try:
            return self.identity_inspector(source_id, relative_path)
        except IndexingServiceError as error:
            suggestion = self._path_suggestion(relative_path)
            source = next(
                (
                    item
                    for item in self.storage_sources()
                    if item.source_id == source_id
                ),
                None,
            )
            display_path = (
                self._host_path(relative_path)
                if source is not None and source.source_type == "local_bind"
                else f"{source.display_name if source else 'source'}:/{relative_path}"
            )
            raise WatchedFolderError(
                "The watched folder is not available under the configured source root.",
                {
                    "folder_path": (
                        f'RokoRAG cannot read "{display_path}". '
                        f"{suggestion}Choose one of the available folders, or ask the "
                        "deployment administrator to mount it beneath the source root "
                        "and restart the Docker services."
                    )
                },
            ) from error

    def _host_path(self, relative_path: str) -> str:
        if not self.host_root:
            return relative_path
        path_module = _path_module(self.host_root)
        return path_module.normpath(
            path_module.join(self.host_root, *PurePosixPath(relative_path).parts)
        )

    def _path_suggestion(self, relative_path: str) -> str:
        if not self.host_root:
            return ""
        root_name = _path_module(self.host_root).basename(
            _path_module(self.host_root).normpath(self.host_root)
        )
        parts = PurePosixPath(relative_path).parts
        if len(parts) > 1 and parts[0].casefold() == root_name.casefold():
            shorter = PurePosixPath(*parts[1:]).as_posix()
            return f'If you meant "{self._host_path(shorter)}", enter "{shorter}". '
        return ""

    @staticmethod
    def _replace_patterns(
        cursor: object,
        folder_id: str,
        includes: tuple[str, ...],
        excludes: tuple[str, ...],
    ) -> None:
        cursor.execute("DELETE FROM crawl.file_patterns WHERE folder_id = %s", (folder_id,))
        rows = [
            (folder_id, pattern, pattern_type)
            for pattern_type, values in (("include", includes), ("exclude", excludes))
            for pattern in values
        ]
        cursor.executemany(
            "INSERT INTO crawl.file_patterns (folder_id, pattern, pattern_type) "
            "VALUES (%s, %s, %s)",
            rows,
        )
