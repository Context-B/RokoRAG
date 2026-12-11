"""Identify source files before indexing.

FileIdentityService evaluates metadata and hashes local or Native content,
updating stored identity via PostgreSQL.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import hashlib
import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from datetime import datetime, timezone

from app.services.persistence_service import PersistenceService
from shared.file_size_policy import check_size


_MIME_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".odp": "application/vnd.oasis.opendocument.presentation",
    ".epub": "application/epub+zip",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".qmd": "text/markdown",
    ".rmd": "text/markdown",
    ".adoc": "text/asciidoc",
    ".asciidoc": "text/asciidoc",
    ".toml": "application/toml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
}


class FileChangedDuringHashError(RuntimeError):
    """Raised when a file is not stable while its content identity is calculated."""


@dataclass(frozen=True, slots=True)
class CalculatedFileIdentity:
    """Hold the digest, byte length, MIME type and timestamp of one stable source."""
    file_hash: str
    file_size: int
    mime_type: str | None
    source_modified_ns: int


class FileIdentityService:
    """Compare live source metadata and bounded hashes with the persisted document fingerprint."""
    def __init__(
        self,
        persistence: PersistenceService | None = None,
        heartbeat: Callable[[int], None] | None = None,
        max_bytes: int | None = None,
    ) -> None:
        self.persistence = persistence or PersistenceService()
        self.heartbeat = heartbeat
        self.max_bytes = max_bytes

    def evaluate(self, event: dict[str, Any]) -> dict[str, Any]:
        """Return an unchanged, deferred or process decision for an authorized source event."""
        file_path = str(event["file_path"])
        path = Path(file_path)
        from app.services.native_file_service import NativeFileService, split_native_path
        if split_native_path(file_path):
            before = NativeFileService().stat(file_path)
            if not before.get('exists') or before.get('directory'):
                raise FileNotFoundError('The Native file is unavailable.')
            modified_ns, size_bytes = before['modifiedNs'], before['size']
        else:
            before = path.stat()
            modified_ns = before.st_mtime_ns
            size_bytes = before.st_size
        check_size(size_bytes, self.max_bytes)
        mime_type = _MIME_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(file_path)[0]
        stored = self.persistence.get_document_identity(file_path)

        enriched = dict(event)
        enriched.update(
            {
                "source_modified_ns": modified_ns,
                "source_size_bytes": size_bytes,
                "mime_type": mime_type,
                "identity_verified": True,
            }
        )

        # Preserve the observed fingerprint even if hashing or a later stage fails.
        event.update(enriched)
        failure=self.persistence.get_retry_state(file_path,event.get('folder_id'))
        same_attempt=bool(failure and event.get('message_id') and str(failure['message_id']) == str(event['message_id']))
        if (failure and not same_attempt and not event.get('force_reindex') and not event.get('retry_incomplete')
                and failure['modified_ns'] == modified_ns and failure['size'] == size_bytes):
            if failure['policy'] == 'manual' or (failure['policy'] == 'cooldown' and datetime.now(timezone.utc) < failure['retry_after']):
                return {'status':'deferred','reason':'retry_policy','event':enriched}

        if (
            not event.get("force_reindex", False)
            and not failure
            and stored is not None
            and stored.status == "indexed"
            and stored.file_hash is not None
            and stored.file_size == size_bytes
            and stored.indexed_source_modified_ns == modified_ns
        ):
            enriched["file_hash"] = stored.file_hash
            self.persistence.refresh_document_identity(
                file_path,
                stored.file_hash,
                size_bytes,
                mime_type,
                modified_ns,
                event.get("folder_id"),
            )
            return {"status": "unchanged", "reason": "metadata_unchanged", "event": enriched}

        calculated = self.calculate(path)
        digest = calculated.file_hash
        modified_ns = calculated.source_modified_ns
        size_bytes = calculated.file_size
        mime_type = calculated.mime_type
        enriched.update(
            {
                "source_modified_ns": modified_ns,
                "source_size_bytes": size_bytes,
                "mime_type": mime_type,
            }
        )

        enriched["file_hash"] = digest
        if (
            not event.get("force_reindex", False)
            and not failure
            and stored is not None
            and stored.status == "indexed"
            and stored.file_hash == digest
        ):
            self.persistence.refresh_document_identity(
                file_path,
                digest,
                size_bytes,
                mime_type,
                modified_ns,
                event.get("folder_id"),
            )
            return {"status": "unchanged", "reason": "content_unchanged", "event": enriched}

        return {"status": "process", "event": enriched}

    def calculate(self, path: Path) -> CalculatedFileIdentity:
        """Hash a stable local or Native file, rejecting size changes beyond the configured cap."""
        from app.services.native_file_service import NativeFileService, split_native_path
        if split_native_path(str(path)):
            with NativeFileService().materialize(str(path), progress=self.heartbeat, max_bytes=self.max_bytes) as local:
                return self.calculate(Path(local))
        before = path.stat()
        check_size(before.st_size, self.max_bytes)
        digest = self._sha256(path)
        after = path.stat()
        check_size(after.st_size, self.max_bytes)
        if after.st_mtime_ns != before.st_mtime_ns or after.st_size != before.st_size:
            raise FileChangedDuringHashError(
                f"File changed while calculating SHA-256: {path}"
            )
        return CalculatedFileIdentity(
            file_hash=digest,
            file_size=after.st_size,
            mime_type=_MIME_TYPES.get(path.suffix.lower())
            or mimetypes.guess_type(str(path))[0],
            source_modified_ns=after.st_mtime_ns,
        )

    def _sha256(self, path: Path) -> str:
        """Hash a local stream incrementally, reporting byte progress and stopping at the first excess byte."""
        digest = hashlib.sha256()
        bytes_hashed = 0
        with path.open("rb") as source:
            while True:
                # A single extra byte distinguishes a file at the limit from a growing file.
                length = 1024 * 1024
                if self.max_bytes is not None:
                    length = min(length, self.max_bytes - bytes_hashed + 1)
                block = source.read(length)
                if not block:
                    break
                check_size(bytes_hashed + len(block), self.max_bytes)
                digest.update(block)
                bytes_hashed += len(block)
                if self.heartbeat is not None:
                    self.heartbeat(bytes_hashed)
        return digest.hexdigest()
