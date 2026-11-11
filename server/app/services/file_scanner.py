# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
from dataclasses import replace
from fnmatch import fnmatch
from pathlib import Path

from app.dataservices.crawl_scope_service import CrawlFolder
from app.services.mount_identity_service import MountIdentityError, MountIdentityService
from shared.crawl_rules import global_exclude_patterns, is_reserved_control_file


class FullScanUnavailableError(RuntimeError):
    """Raised when a crawl scope cannot be inventoried completely."""


class FileScanner:


    @staticmethod
    def _absolute_path(path: str | Path) -> str:
        return os.path.abspath(os.path.expanduser(os.fspath(path)))

    @staticmethod
    def _path_key(path: str | Path) -> str:
        return os.path.normcase(os.path.normpath(os.fspath(path)))

    @staticmethod
    def _validate_roots(roots: tuple[str, ...]) -> None:
        for root in roots:
            root_path = Path(root)
            try:
                if not root_path.is_dir():
                    raise NotADirectoryError(root)
                with os.scandir(root_path):
                    pass
            except OSError as error:
                raise FullScanUnavailableError(
                    f"Crawl root is unavailable: {root_path} ({error})"
                ) from error

    @classmethod
    def _is_within(cls, candidate: Path, root: Path) -> bool:
        try:
            return os.path.commonpath(
                [cls._path_key(candidate), cls._path_key(root)]
            ) == cls._path_key(root)
        except ValueError:
            return False

    @staticmethod
    def _match_patterns(
        file_path: Path,
        patterns: list[str],
        root_path: Path | None = None,
    ) -> str | None:
        candidates = [file_path.name, file_path.as_posix()]
        if root_path is not None:
            try:
                candidates.append(file_path.relative_to(root_path).as_posix())
            except ValueError:
                pass
        for pattern in patterns:
            if any(fnmatch(candidate, pattern) for candidate in candidates):
                return pattern
        return None

    @classmethod
    def _match_rules(
        cls,
        file_path: Path,
        include_patterns: tuple[str, ...],
        exclude_patterns: tuple[str, ...],
        root_path: Path,
    ) -> str | None:
        if is_reserved_control_file(file_path):
            return None
        if cls._match_patterns(file_path, list(global_exclude_patterns() + exclude_patterns), root_path) is not None:
            return None
        return cls._match_patterns(
            file_path,
            list(include_patterns or ("*",)),
            root_path,
        )

    @classmethod
    def _absolute_folder(cls, folder: CrawlFolder) -> CrawlFolder:
        return CrawlFolder(
            root_path=cls._absolute_path(folder.root_path),
            source_id=folder.source_id,
            source_type=folder.source_type,
            source_root=folder.source_root,
            relative_path=folder.relative_path,
            include_patterns=folder.include_patterns or ("*",),
            exclude_patterns=folder.exclude_patterns,
            folder_id=folder.folder_id,
            is_active=folder.is_active,
            configured_path=folder.configured_path,
            expected_device_id=folder.expected_device_id,
            expected_directory_id=folder.expected_directory_id,
        )

    @staticmethod
    def _capture_folder_identities(
        folders: tuple[CrawlFolder, ...],
    ) -> tuple[tuple[CrawlFolder, ...], dict[str, str]]:
        captured: list[CrawlFolder] = []
        source_mounts: dict[str, str] = {}
        try:
            for folder in folders:
                if folder.relative_path is None:
                    captured.append(folder)
                    continue
                service = MountIdentityService(folder.source_root)
                if folder.source_type and folder.source_root:
                    if folder.source_root not in source_mounts:
                        source_mounts[
                            folder.source_root
                        ] = service.source_mount_identity()
                identity = service.inspect(folder.relative_path)
                captured.append(
                    replace(
                        folder,
                        expected_device_id=identity.device_id,
                        expected_directory_id=identity.directory_id,
                    )
                )
        except MountIdentityError as error:
            raise FullScanUnavailableError(str(error)) from error
        return tuple(captured), source_mounts

    @staticmethod
    def _validate_folder_identities(
        folders: tuple[CrawlFolder, ...],
        source_mounts: dict[str, str] | None = None,
    ) -> None:
        for folder in folders:
            if folder.relative_path is None:
                continue
            try:
                service = MountIdentityService(folder.source_root)
                if folder.source_type and folder.source_root:
                    expected_mount = (source_mounts or {}).get(folder.source_root)
                    if (
                        expected_mount is None
                        or service.source_mount_identity() != expected_mount
                    ):
                        raise MountIdentityError(
                            "The storage source was remounted while the indexing "
                            "inventory was being built."
                        )
                service.verify(
                    folder.relative_path,
                    folder.expected_device_id,
                    folder.expected_directory_id,
                )
            except MountIdentityError as error:
                raise FullScanUnavailableError(str(error)) from error
