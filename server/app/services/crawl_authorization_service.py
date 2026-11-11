# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
from fnmatch import fnmatch
from pathlib import Path
from uuid import UUID

from app.dataservices.crawl_scope_service import CrawlFolder, CrawlScopeService
from app.services.mount_identity_service import MountIdentityService
from shared.crawl_rules import is_reserved_control_file


class CrawlAuthorizationError(RuntimeError):
    """Raised when a file event is outside its enrolled, verified crawl scope."""


class CrawlAuthorizationService:
    def __init__(
        self,
        scope_service: CrawlScopeService | None = None,
        identity_service: MountIdentityService | None = None,
    ) -> None:
        self.scope_service = scope_service or CrawlScopeService()
        self.identity_service = identity_service or MountIdentityService()

    def authorize(self, folder_id: str | UUID, file_path: str) -> CrawlFolder:
        identifier = UUID(str(folder_id))
        folders = tuple(
            folder
            for folder in self.scope_service.get_scope().resolved_folders()
        )
        folder = next((item for item in folders if item.folder_id == identifier), None)
        if folder is None or not folder.is_active or folder.relative_path is None:
            raise CrawlAuthorizationError(
                "The file event does not reference an active enrolled folder."
            )
        if folder.source_type == 'native_agent':
            from app.services.native_file_service import NativeFileService
            NativeFileService().inspect(str(folder.source_id), folder.relative_path)
        else:
            self._inspect_local(folder)

        candidate = Path(file_path)
        if is_reserved_control_file(candidate):
            raise CrawlAuthorizationError('The file event references reserved application metadata.')
        root = Path(folder.root_path)
        if not self._within(candidate, root):
            raise CrawlAuthorizationError('The file event is outside its enrolled folder.')
        owners = [item for item in folders if item.source_id == folder.source_id and self._within(candidate, Path(item.root_path))]
        owner = max(owners, key=lambda item: len(Path(item.root_path).parts), default=None)
        if owner is None or owner.folder_id != identifier or not owner.is_active:
            raise CrawlAuthorizationError('The file event belongs to a more specific enrolled folder.')
        relative = candidate.relative_to(root)
        values = (candidate.name, relative.as_posix(), candidate.as_posix())
        includes, excludes = folder.include_patterns or ('*',), folder.exclude_patterns
        if folder.source_type == 'native_agent':
            values = tuple(value.casefold() for value in values)
            includes = tuple(p.casefold() for p in includes)
            excludes = tuple(p.casefold() for p in excludes)
        if any(fnmatch(value, pattern) for pattern in excludes for value in values) or not any(
            fnmatch(value, pattern) for pattern in includes for value in values):
            raise CrawlAuthorizationError('The file event is excluded by its enrolled folder rules.')
        return folder

    def _inspect_local(self, folder):
        identity_service = (
            self.identity_service
            if folder.source_root is None
            else MountIdentityService(folder.source_root)
        )
        if folder.source_type and folder.source_root:
            identity_service.source_mount_identity()
        identity_service.inspect(folder.relative_path)

    @staticmethod
    def _within(candidate: Path, root: Path) -> bool:
        try:
            return os.path.commonpath(
                (os.path.normcase(str(candidate)), os.path.normcase(str(root)))
            ) == os.path.normcase(str(root))
        except ValueError:
            return False
