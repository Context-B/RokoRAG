# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import ntpath
import os
import posixpath
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

import psycopg


MAX_QUERY_LENGTH = 4096
DEFAULT_PAGE_SIZE = 50


class IndexCheckerError(RuntimeError):
    """Raised when an index lookup cannot be validated or completed."""


@dataclass(frozen=True, slots=True)
class IndexedFileSummary:
    document_id: str
    file_path: str
    file_name: str
    folder_path: str | None
    status: str
    file_size: int | None
    mime_type: str | None
    last_seen_at: datetime | None
    processed_at: datetime | None


@dataclass(frozen=True, slots=True)
class IndexLookupResult:
    query: str
    normalized_query: str
    lookup_kind: str
    page: int
    page_size: int
    total: int
    items: tuple[IndexedFileSummary, ...]

    @property
    def first_item_number(self) -> int:
        return ((self.page - 1) * self.page_size) + 1 if self.items else 0

    @property
    def last_item_number(self) -> int:
        return self.first_item_number + len(self.items) - 1 if self.items else 0

    @property
    def has_previous_page(self) -> bool:
        return self.page > 1

    @property
    def has_next_page(self) -> bool:
        return self.page * self.page_size < self.total


class IndexCheckerService:
    def __init__(
        self,
        database_url: str,
        host_root: str,
        runtime_root: str,
        case_sensitive: bool,
        connector: Callable[..., Any] = psycopg.connect,
    ) -> None:
        self.database_url = database_url
        self.host_root = host_root
        self.runtime_root = posixpath.normpath(runtime_root.replace("\\", "/"))
        self.case_sensitive = case_sensitive
        self.connector = connector

    @classmethod
    def from_environment(cls) -> IndexCheckerService:
        host_root = os.environ.get("CRAWL_HOST_ROOT", "").strip()
        runtime_root = os.environ.get(
            "CRAWL_RUNTIME_ROOT", "/data/rokorag/sources/local"
        ).strip()
        configured_case = os.environ.get("CRAWL_PATH_CASE_SENSITIVE", "").strip().lower()
        if configured_case and configured_case not in {"true", "false"}:
            raise IndexCheckerError(
                "CRAWL_PATH_CASE_SENSITIVE must be true, false, or unset."
            )
        case_sensitive = (
            configured_case == "true"
            if configured_case
            else not _is_windows_path(host_root)
        )
        return cls(
            os.environ["DATABASE_URL"],
            host_root,
            runtime_root,
            case_sensitive,
        )

    def search(
        self,
        query: str,
        *,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> IndexLookupResult:
        if page < 1:
            raise IndexCheckerError("The result page must be one or greater.")
        if page_size < 1 or page_size > DEFAULT_PAGE_SIZE:
            raise IndexCheckerError(
                f"The result page size must be between 1 and {DEFAULT_PAGE_SIZE}."
            )

        supplied = query.strip()
        if not supplied:
            raise IndexCheckerError("Enter a filename or a full path.")
        if "\x00" in supplied or len(supplied) > MAX_QUERY_LENGTH:
            raise IndexCheckerError(
                f"The lookup must be {MAX_QUERY_LENGTH} characters or fewer and cannot contain NUL characters."
            )

        if "/" not in supplied and "\\" not in supplied:
            lookup_kind = "filename"
            normalized = supplied
            column = "document.file_name"
        else:
            lookup_kind = "path"
            normalized = self.normalize_full_path(supplied)
            column = "document.file_path"

        predicate = (
            f"{column} = %s"
            if self.case_sensitive
            else f"lower({column}) = lower(%s)"
        )
        count_query = f"SELECT count(*) FROM indexing.documents AS document WHERE {predicate}"
        select_query = f"""
            SELECT
                document.id,
                document.file_path,
                document.file_name,
                COALESCE(folder.relative_path, folder.folder_path),
                document.status,
                document.file_size,
                document.mime_type,
                document.last_seen_at,
                document.processed_at
            FROM indexing.documents AS document
            LEFT JOIN crawl.folders AS folder ON folder.id = document.folder_id
            WHERE {predicate}
            ORDER BY document.file_path, document.id
            LIMIT %s OFFSET %s
        """
        offset = (page - 1) * page_size
        try:
            with self.connector(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(count_query, (normalized,))
                    total = int(cursor.fetchone()[0])
                    cursor.execute(select_query, (normalized, page_size, offset))
                    items = tuple(
                        IndexedFileSummary(
                            document_id=str(row[0]),
                            file_path=str(row[1]),
                            file_name=str(row[2]),
                            folder_path=str(row[3]) if row[3] is not None else None,
                            status=str(row[4]),
                            file_size=int(row[5]) if row[5] is not None else None,
                            mime_type=str(row[6]) if row[6] is not None else None,
                            last_seen_at=row[7],
                            processed_at=row[8],
                        )
                        for row in cursor.fetchall()
                    )
        except psycopg.Error as error:
            raise IndexCheckerError("Unable to query the document index.") from error

        return IndexLookupResult(
            query=supplied,
            normalized_query=normalized,
            lookup_kind=lookup_kind,
            page=page,
            page_size=page_size,
            total=total,
            items=items,
        )

    def normalize_full_path(self, supplied: str) -> str:
        if _is_windows_path(supplied):
            if not self.host_root or not _is_windows_path(self.host_root):
                raise IndexCheckerError(
                    "The supplied Windows path cannot be mapped because no Windows host root is configured."
                )
            relative = _relative_path(supplied, self.host_root, ntpath, False)
            return _runtime_path(self.runtime_root, relative)

        candidate = posixpath.normpath(supplied.replace("\\", "/"))
        if not posixpath.isabs(candidate):
            raise IndexCheckerError("Enter a filename or an absolute full path.")
        try:
            _relative_path(candidate, self.runtime_root, posixpath, self.case_sensitive)
            return candidate
        except IndexCheckerError:
            if self.host_root and not _is_windows_path(self.host_root):
                relative = _relative_path(
                    candidate,
                    self.host_root,
                    posixpath,
                    self.case_sensitive,
                )
                return _runtime_path(self.runtime_root, relative)
            raise IndexCheckerError(
                "The full path must be beneath the configured source root."
            )


def _is_windows_path(value: str) -> bool:
    drive, _ = ntpath.splitdrive(value)
    return bool(drive) or "\\" in value


def _relative_path(
    candidate: str,
    root: str,
    path_module: Any,
    case_sensitive: bool,
) -> str:
    normalized_candidate = path_module.normpath(candidate)
    normalized_root = path_module.normpath(root)
    compared_candidate = (
        normalized_candidate if case_sensitive else normalized_candidate.casefold()
    )
    compared_root = normalized_root if case_sensitive else normalized_root.casefold()
    try:
        if path_module.commonpath((compared_candidate, compared_root)) != compared_root:
            raise IndexCheckerError("The full path is outside the configured source root.")
        if path_module is posixpath and not case_sensitive:
            root_parts = normalized_root.split("/")
            relative = "/".join(normalized_candidate.split("/")[len(root_parts) :])
        else:
            relative = path_module.relpath(normalized_candidate, normalized_root)
    except ValueError as error:
        raise IndexCheckerError("The full path is outside the configured source root.") from error
    if relative in {"", "."} or relative == ".." or relative.startswith(f"..{path_module.sep}"):
        raise IndexCheckerError("Enter the full path of a file beneath the configured source root.")
    return relative


def _runtime_path(runtime_root: str, relative: str) -> str:
    parts = relative.replace("\\", "/").split("/")
    return posixpath.normpath(posixpath.join(runtime_root, *parts))
