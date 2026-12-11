"""Adapters used by the file runner to normalize, parse and embed one file.

The runner calls _normalize_file_change, _iter_parsed_chunks and
_embed_local_batch. These stages read file and database state and call the
configured parsing and embedding services.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations
import json
import os
import stat
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID
from app.core.config import settings
from app.core.parsers import UnsupportedFileFormatError
from app.dataservices.crawl_scope_service import CrawlScopeService
from app.dataservices.file_type_service import FileTypeService
from app.services.crawl_authorization_service import CrawlAuthorizationService
from app.services.embedding_service import EmbeddingService
from app.services.parsing_service import ParsingService
from app.services.persistence_service import PersistenceService


def _normalize_file_change(event: dict[str, Any]) -> dict[str, Any]:
    """Authorize a queued path and attach fresh source metadata, resolving stale deletes to updates."""
    from app.services.native_file_service import NativeFileService, split_native_path
    from app.services.native_storage_service import NativeStorageError
    native = split_native_path(str(event['file_path']))
    if native and event['operation'] == 'delete':
        # Missing files may be removed; excluded but existing files are retained.
        # Verify source access and an active ancestor without requiring the deleted
        # path itself to continue matching those rules.
        from app.services.crawl_authorization_service import CrawlAuthorizationError
        folders = CrawlScopeService().get_scope(source_id=UUID(native[0])).resolved_folders()
        owners = [f for f in folders if CrawlAuthorizationService._within(Path(str(event['file_path'])), Path(f.root_path))]
        active = [f for f in owners if f.is_active]
        if not active:
            raise RuntimeError('Native deletion is outside the current watched scope.')
        client = NativeFileService()
        ancestor = max(active, key=lambda f: len(Path(f.root_path).parts))
        client.inspect(native[0], ancestor.relative_path or '.')
        metadata = client.stat(str(event['file_path']))
        if metadata.get('exists') and not metadata.get('directory'):
            owner = max(owners, key=lambda f: len(Path(f.root_path).parts))
            try:
                CrawlAuthorizationService().authorize(str(owner.folder_id), str(event['file_path']))
            except CrawlAuthorizationError:
                raise RuntimeError('File still exists but is outside current indexing rules; deletion was not applied.') from None
            return {**event, 'operation':'update', 'folder_id':str(owner.folder_id),
                    'source_modified_ns':metadata['modifiedNs'], 'source_size_bytes':metadata['size']}
        if metadata.get('exists') is False and metadata.get('confirmedMissing') is True:
            return dict(event)
        raise NativeStorageError('Native did not confirm a missing file; deletion was not applied.')
    if native and not event.get('folder_id'):
        scope = CrawlScopeService().get_scope(source_id=UUID(native[0]))
        candidates = [folder for folder in scope.resolved_folders()
                      if CrawlAuthorizationService._within(Path(str(event['file_path'])), Path(folder.root_path))]
        owner = max(candidates, key=lambda folder: len(Path(folder.root_path).parts), default=None)
        if owner is None or not owner.is_active:
            raise RuntimeError('Native file no longer belongs to an active watched folder.')
        event = {**event, 'folder_id': str(owner.folder_id)}
    if event.get("folder_id"):
        CrawlAuthorizationService().authorize(
            str(event["folder_id"]),
            str(event["file_path"]),
        )
    path = Path(str(event["file_path"]))
    normalized = dict(event)
    if native:
        metadata = NativeFileService().stat(str(path))
        if not metadata.get('exists'):
            if event['operation'] == 'delete':
                return normalized
            raise FileNotFoundError('Changed Native file is not currently available.')
        if metadata['directory']:
            raise RuntimeError('The Native path now refers to a directory.')
        if event['operation'] == 'delete':
            normalized['operation'] = 'update'
        normalized.update(source_modified_ns=metadata['modifiedNs'], source_size_bytes=metadata['size'])
        return normalized
    # Only a confirmed missing path authorizes deletion. A failed stat must
    # preserve any searchable content while the source is unavailable.
    try:
        metadata = path.stat()
    except FileNotFoundError:
        if event['operation'] == 'delete':
            return normalized
        raise
    if not stat.S_ISREG(metadata.st_mode):
        if event['operation'] == 'delete':
            return normalized
        raise FileNotFoundError(f"Changed file is not currently available: {path}")
    if event['operation'] == 'delete':
        normalized['operation'] = 'update'
    normalized.update(source_modified_ns=metadata.st_mtime_ns, source_size_bytes=metadata.st_size)
    return normalized

def _resolve_file_type(event: dict[str, Any]) -> dict[str, Any]:
    file_path = str(event["file_path"])
    parser_candidates = _compatible_parser_candidates(
        file_path,
        FileTypeService().get_parser_candidates(file_path),
    )
    return {
        "supported": bool(parser_candidates),
        "parser_candidates": parser_candidates,
    }

def _compatible_parser_candidates(
    file_path: str,
    parser_candidates: list[str],
) -> list[str]:
    from app.dataservices.docling_api_client import DoclingApiClient

    return [
        parser_name
        for parser_name in parser_candidates
        if parser_name != "docling"
        or DoclingApiClient._resolve_from_format(Path(file_path)) is not None
    ]

def _resolve_embedding_profile() -> dict[str, Any]:
    profile = EmbeddingService().get_active_profile()
    model_reference = (
        profile.fastembed_model_name
        if profile.route_type == "local_fastembed"
        else profile.bifrost_model_id
    )
    if not model_reference:
        raise RuntimeError(f"Embedding profile {profile.profile_name} has no model assigned.")
    return {
        "profile_name": profile.profile_name,
        "route_type": profile.route_type,
        "model_reference": model_reference,
        "vector_dimensions": profile.vector_dimensions,
        "embedding_batch_size": profile.embedding_batch_size,
        "chunk_chars": profile.chunk_chars,
        "chunk_target_tokens": profile.chunk_target_tokens,
    }

def _iter_parsed_chunks(request, heartbeat):
    """Yield parser text from a verified source snapshot, applying the worker size limit before parser access."""
    event = request['event']
    file_path = str(event['file_path'])
    heartbeat({'stage': 'Reading'})
    parsing = ParsingService()
    parsed = None
    unsupported_results = []
    parser_candidates = request.get("parser_candidates")
    if parser_candidates is None:
        parser_candidates = FileTypeService().get_parser_candidates(file_path)
    parser_candidates = _compatible_parser_candidates(file_path, parser_candidates)
    if not parser_candidates:
        raise UnsupportedFileFormatError(
            f"No selected parser supports the format of {file_path}."
        )
    from app.services.native_file_service import NativeFileService, split_native_path
    if split_native_path(file_path):
        if not event.get('folder_id'):
            raise RuntimeError('Native indexing requires an enrolled folder.')
        CrawlAuthorizationService().authorize(str(event['folder_id']), file_path)
    with NativeFileService().materialize(file_path, expected_hash=event.get('file_hash'), max_bytes=request.get('max_bytes')) as parse_path:
        for parser_name in parser_candidates:
            heartbeat({'stage': 'Parsing', 'parser': parser_name})
            if parser_name == "text":
                request['ocr_requested'] = False
                with open(parse_path, encoding="utf-8", errors="ignore") as source:
                    while chunk := source.read(8192):
                        yield chunk
                return
            if parser_name == 'docling':
                from app.dataservices.docling_api_client import DoclingApiClient
                yield from DoclingApiClient().iter_chunks(parse_path, stop=request.get('stop'),
                    check=request.get('check', lambda: None), progress=heartbeat, ocr_context=request)
                return
            # Whole-tree structured parsers are only used for small inputs.
            # Large structured text remains useful as bounded raw text chunks.
            if Path(parse_path).stat().st_size > int(os.environ.get('PIPELINE_BUFFER_BYTES', str(4 * 1024 * 1024))) // 8:
                request['ocr_requested'] = False
                with open(parse_path, encoding='utf-8', errors='ignore') as source:
                    while chunk := source.read(8192):
                        yield chunk
                return
            parsed = parsing.parse(parse_path, parser_name=parser_name)
            unsupported_results.append(getattr(parsed, 'unsupported', False) is True)
            if parsed.success:
                request['ocr_requested'] = False
                
                for item in parsed.chunks or [parsed.content]:
                    for offset in range(0, len(item), 8192):
                        yield item[offset:offset + 8192]
                return
    if not parsed or not parsed.success:
        if unsupported_results and all(unsupported_results):
            raise UnsupportedFileFormatError(f'No selected parser supports the format of {file_path}.')
        raise RuntimeError(f"Unable to parse {file_path}: {parsed.error if parsed else 'no parser result'}")

# Local CPU inference on large batches can take minutes. Use the same window
# for a single request and for waiting to acquire an inference slot.
LOCAL_EMBED_TIMEOUT_SECONDS = 600


class EmbeddingCapacityBusy(RuntimeError):
    """FastEmbed is healthy but all of its bounded execution slots are occupied."""


def _embed_local_batch(
    texts: list[str],
    model_name: str,
    dimensions: int,
    context: dict[str, Any],
    *, preparation_id: str | None = None,
) -> list[float]:
    """Send a batch of texts and trace metadata to local inference and return its vectors.

    A capacity refusal is retryable without changing the input. The caller
    handles oversized input and verifies the returned vector dimensions.
    """
    body = json.dumps(
        {
            "model_name": model_name,
            "texts": texts,
            "dimensions": dimensions,
            "context": context,
            "preparation_id": preparation_id,
        }
    ).encode("utf-8")
    request = Request(
        f"{settings.fastembed_url.rstrip('/')}/embed",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=LOCAL_EMBED_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        if error.code == 503 and error.headers.get("X-ROKORAG-Embedding-Busy") == "1":
            raise EmbeddingCapacityBusy("FastEmbed capacity is occupied") from error
        detail = ""
        try:
            response_body = json.loads(error.read().decode("utf-8"))
            detail = str(response_body.get("detail") or "").strip()
        except (AttributeError, UnicodeDecodeError, json.JSONDecodeError):
            pass
        message = f"FastEmbed request failed: HTTP {error.code} {error.reason}"
        if detail:
            message = f"{message}: {detail}"
        raise RuntimeError(message) from error
    except (URLError, TimeoutError) as error:
        raise RuntimeError(f"FastEmbed request failed: {error}") from error
    vectors = payload.get("embeddings") or []
    if len(vectors) != len(texts) or any(len(vector) != dimensions for vector in vectors):
        raise RuntimeError("FastEmbed returned an invalid embedding response.")
    return [[float(value) for value in vector] for vector in vectors]


def _embed_local(
    text: str,
    model_name: str,
    dimensions: int,
    context: dict[str, Any],
) -> list[float]:
    return _embed_local_batch([text], model_name, dimensions, context)[0]
