# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import ntpath
import os
import posixpath
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from uuid import UUID

import psycopg

from app.core.config import settings
from app.services.mount_identity_service import normalize_relative_path


@dataclass(frozen=True, slots=True)
class CrawlFolder:
    root_path: str
    source_id: UUID | None = None
    source_type: str | None = None
    source_root: str | None = None
    relative_path: str | None = None
    include_patterns: tuple[str, ...] = ("*",)
    exclude_patterns: tuple[str, ...] = ()
    folder_id: UUID | None = None
    is_active: bool = True
    configured_path: str | None = None
    expected_device_id: str | None = None
    expected_directory_id: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "root_path": self.root_path,
            "source_id": str(self.source_id) if self.source_id else None,
            "source_type": self.source_type,
            "source_root": self.source_root,
            "relative_path": self.relative_path,
            "include_patterns": list(self.include_patterns),
            "exclude_patterns": list(self.exclude_patterns),
            "folder_id": str(self.folder_id) if self.folder_id else None,
            "is_active": self.is_active,
            "configured_path": self.configured_path,
            "expected_device_id": self.expected_device_id,
            "expected_directory_id": self.expected_directory_id,
        }

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> CrawlFolder:
        identifier = value.get("folder_id")
        source_identifier = value.get("source_id")
        return cls(
            root_path=str(value["root_path"]),
            source_id=UUID(str(source_identifier)) if source_identifier else None,
            source_type=(
                str(value["source_type"]) if value.get("source_type") else None
            ),
            source_root=(
                str(value["source_root"]) if value.get("source_root") else None
            ),
            relative_path=(
                str(value["relative_path"]) if value.get("relative_path") else None
            ),
            include_patterns=tuple(
                str(item) for item in value.get("include_patterns", ["*"])
            ),
            exclude_patterns=tuple(
                str(item) for item in value.get("exclude_patterns", [])
            ),
            folder_id=UUID(str(identifier)) if identifier else None,
            is_active=bool(value.get("is_active", True)),
            configured_path=(
                str(value["configured_path"])
                if value.get("configured_path")
                else None
            ),
            expected_device_id=(
                str(value["expected_device_id"])
                if value.get("expected_device_id")
                else None
            ),
            expected_directory_id=(
                str(value["expected_directory_id"])
                if value.get("expected_directory_id")
                else None
            ),
        )


@dataclass(slots=True)
class CrawlScope:
    roots: list[str]
    glob_patterns: list[str]
    source: str = "database"
    folders: list[CrawlFolder] = field(default_factory=list)

    def resolved_folders(self) -> tuple[CrawlFolder, ...]:
        if self.folders:
            return tuple(self.folders)
        patterns = tuple(self.glob_patterns or ["*"])
        return tuple(
            CrawlFolder(root_path=root, include_patterns=patterns) for root in self.roots
        )


class CrawlScopeService:
    def __init__(
        self,
        database_url: str | None = None,
        *,
        runtime_root: str | None = None,
    ) -> None:
        self.database_url = database_url or settings.database_url
        self.runtime_root = (
            runtime_root
            or os.environ.get("CRAWL_RUNTIME_ROOT")
            or "/data/rokorag/sources/local"
        )

    def get_scope(
        self,
        *,
        source_id: UUID | None = None,
        folder_id: UUID | None = None,
    ) -> CrawlScope:
        if source_id and folder_id:
            raise ValueError("Select either a storage source or a watched folder.")
        requested_source_id, requested_folder_id = source_id, folder_id
        with psycopg.connect(self.database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT f.id, f.folder_path, f.relative_path, f.is_active,
                           f.filesystem_device_id, f.filesystem_directory_id,
                           p.pattern_type, p.pattern,
                           s.id, s.source_type, s.runtime_path
                    FROM crawl.folders AS f
                    JOIN crawl.storage_sources AS s ON s.id = f.source_id
                    LEFT JOIN crawl.file_patterns AS p
                      ON p.folder_id = f.id AND p.enabled
                    WHERE s.is_active
                    ORDER BY s.id, f.folder_path, p.pattern_type, p.pattern
                    """
                )
                rows = cursor.fetchall()

        folders_by_id: dict[UUID, dict[str, object]] = {}
        for (
            folder_id,
            configured_path,
            relative_path,
            is_active,
            device_id,
            directory_id,
            pattern_type,
            pattern,
            source_id,
            source_type,
            source_root,
        ) in rows:
            if not relative_path:
                raise ValueError(
                    f"Watched folder {configured_path!s} has no canonical relative path."
                )
            normalized_relative = normalize_relative_path(str(relative_path))
            folder = folders_by_id.setdefault(
                folder_id,
                {
                    "configured_path": str(configured_path),
                    "relative_path": normalized_relative,
                    "is_active": bool(is_active),
                    "device_id": str(device_id) if device_id else None,
                    "directory_id": str(directory_id) if directory_id else None,
                    "source_id": source_id,
                    "source_type": str(source_type),
                    "source_root": str(source_root),
                    "include": [],
                    "exclude": [],
                },
            )
            if pattern_type in {"include", "exclude"} and pattern:
                folder[str(pattern_type)].append(str(pattern))

        folders = [
            CrawlFolder(
                folder_id=folder_id,
                source_id=values["source_id"],
                source_type=str(values["source_type"]),
                source_root=str(values["source_root"]),
                configured_path=str(values["relative_path"]),
                relative_path=str(values["relative_path"]),
                root_path=self._runtime_path(
                    str(values["relative_path"]), str(values["source_root"])
                ),
                is_active=bool(values["is_active"]),
                expected_device_id=values["device_id"],
                expected_directory_id=values["directory_id"],
                include_patterns=tuple(values["include"]) or ("*",),
                exclude_patterns=tuple(values["exclude"]),
            )
            for folder_id, values in folders_by_id.items()
        ]
        selected_folders = self._select_folders(
            folders, source_id=requested_source_id, folder_id=requested_folder_id
        )
        return CrawlScope(
            roots=[
                folder.root_path for folder in selected_folders if folder.is_active
            ],
            glob_patterns=["*"],
            source="database",
            folders=selected_folders,
        )

    @staticmethod
    def _select_folders(
        folders: list[CrawlFolder],
        *,
        source_id: UUID | None,
        folder_id: UUID | None,
    ) -> list[CrawlFolder]:
        if source_id:
            return [folder for folder in folders if folder.source_id == source_id]
        if not folder_id:
            return folders

        target = next(
            (folder for folder in folders if folder.folder_id == folder_id), None
        )
        if target is None:
            return []

        target_path = PurePosixPath(target.relative_path or "")
        selected: list[CrawlFolder] = []
        for folder in folders:
            if folder.source_id != target.source_id:
                continue
            candidate_path = PurePosixPath(folder.relative_path or "")
            if folder.folder_id == folder_id:
                selected.append(folder)
            elif target_path in candidate_path.parents:
                # Nested watched folders remain pruning boundaries but are not
                # included in a job explicitly scoped to their parent.
                selected.append(replace(folder, is_active=False))
        return selected

    def _runtime_path(self, relative_path: str, source_root: str | None = None) -> str:
        normalized = normalize_relative_path(relative_path)
        root = source_root or self.runtime_root
        runtime_module = _path_module(root)
        return runtime_module.normpath(
            runtime_module.join(root, *PurePosixPath(normalized).parts)
        )

def _path_module(path: str):
    drive, _ = ntpath.splitdrive(path)
    if drive or "\\" in path:
        return ntpath
    return posixpath
