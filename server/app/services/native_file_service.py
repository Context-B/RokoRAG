"""Resolve and materialize Native sources.

NativeFileService reads remote metadata and streams files into temporary
parse snapshots, removing them when the caller finishes.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from uuid import UUID

from shared.file_size_policy import check_size

from app.services.native_storage_service import NativeStorageService, NativeStorageError
from app.services.mount_identity_service import normalize_relative_path, MountIdentityError

PREFIX = '/data/rokorag/sources/native/'


def source_path(source_id: str, relative: str = '.') -> str:
    relative = normalize_relative_path(relative)
    return (PurePosixPath(PREFIX) / str(UUID(str(source_id))) / relative).as_posix()


def split_native_path(path: str) -> tuple[str, str] | None:
    if not path.startswith(PREFIX):
        return None
    identifier, _, relative = path[len(PREFIX):].partition('/')
    return str(UUID(identifier)), normalize_relative_path(relative or '.')


class NativeFileService:
    def __init__(self, client=None):
        self.client = client or NativeStorageService()

    def request(self, source_id, operation, path='.', *, generation=None, identity=None):
        try:
            path = normalize_relative_path(path)
        except MountIdentityError as error:
            raise NativeStorageError(str(error), 422) from None
        result = self.client.request('POST', f'/{UUID(str(source_id))}/files/{operation}',
            {'path': path, 'generation': generation, 'identity': identity}, limit=4 * 1024 * 1024)
        if not isinstance(result, dict) or not isinstance(result.get('generation'), str) or not isinstance(result.get('identity'), str):
            raise NativeStorageError('The Native Agent returned an incompatible file response.')
        if generation is not None and result['generation'] != generation:
            raise NativeStorageError('The Native source changed during the operation.')
        if identity is not None and result['identity'] != identity:
            raise NativeStorageError('The Native file or folder changed during the operation.')
        return result

    def inspect(self, source_id, relative='.'):
        return self.request(source_id, 'inspect', relative)

    def children(self, source_id, relative='.', *, folders_only=False, **expected):
        result = self.request(source_id, 'folders' if folders_only else 'children', relative, **expected)
        if not isinstance(result.get('entries'), list):
            raise NativeStorageError('The Native Agent returned an invalid folder listing.')
        parent = PurePosixPath(normalize_relative_path(relative))
        try:
            for entry in result['entries']:
                path = PurePosixPath(normalize_relative_path(entry['relativePath']))
                if str(path.parent).casefold() != str(parent).casefold() or not isinstance(entry.get('directory'), bool):
                    raise NativeStorageError('The Native Agent returned a path outside the requested folder.')
        except (MountIdentityError, KeyError, TypeError, AttributeError):
            raise NativeStorageError('The Native Agent returned an invalid folder entry.') from None
        return result

    def iter_children(self, source_id: str, relative: str = '.'):
        """Yield one direct child at a time from the Native gRPC stream."""
        if os.environ.get('NATIVE_AGENT_CLIENT_MODE', '').strip().lower() != 'grpc':
            yield from self.children(source_id, relative)['entries']
            return

        import grpc
        from rokorag.native.v1 import common_pb2, storage_data_pb2, storage_data_pb2_grpc

        address = os.environ.get('NATIVE_AGENT_GRPC_ADDRESS', '127.0.0.1:7445')
        timeout = float(os.environ.get('NATIVE_AGENT_INVENTORY_TIMEOUT_SECONDS', '1800'))
        options = (("grpc.default_authority", "localhost"),) if address.startswith('unix:') else ()
        channel = grpc.insecure_channel(address, options=options)
        try:
            stream = storage_data_pb2_grpc.StorageDataStub(channel).ListDirectory(
                storage_data_pb2.ListDirectoryRequest(
                    path=common_pb2.RelativePath(
                        source_id=str(UUID(str(source_id))),
                        value=normalize_relative_path(relative),
                    )
                ),
                timeout=timeout,
            )
            for entry in stream:
                if entry.path.source_id != str(UUID(str(source_id))):
                    raise NativeStorageError(
                        'The Native Agent returned a mismatched source UUID.'
                    )
                if entry.entry_kind not in {'file', 'directory'}:
                    raise NativeStorageError(
                        'The Native Agent returned an invalid directory entry.'
                    )
                yield {
                    'relativePath': normalize_relative_path(entry.path.value),
                    'directory': entry.entry_kind == 'directory',
                    'identity': entry.file_version,
                    'modifiedNs': (
                        int(entry.modified_at.seconds) * 1_000_000_000
                        + int(entry.modified_at.nanos)
                    ),
                    'size': int(entry.size),
                }
        except grpc.RpcError as error:
            raise NativeStorageError(
                f'The Native Agent directory stream failed ({error.code().name}).'
            ) from error
        finally:
            channel.close()

    def stat(self, path: str):
        location = split_native_path(path)
        if location is None:
            raise ValueError('A Native source path is required.')
        return self.request(*location[:1], 'stat', location[1])

    def is_file(self, path: str, *, max_bytes=None) -> bool:
        """Ask the Native Agent whether a virtual document path is still a file."""
        metadata = self.stat(path)
        exists = metadata.get('exists')
        if not isinstance(exists, bool):
            raise NativeStorageError('The Native Agent returned invalid file metadata.')
        if not exists:
            if metadata.get('confirmedMissing') is not True:
                raise NativeStorageError('Native cannot confirm that the file is missing. Update Native and retry.')
            return False
        if not isinstance(metadata.get('directory'), bool):
            raise NativeStorageError('The Native Agent returned invalid file metadata.')
        if not metadata['directory'] and max_bytes is not None:
            check_size(metadata.get('size'), max_bytes)
        return not metadata['directory']

    @contextmanager
    def materialize(self, path: str, *, expected_hash=None, progress=None, max_bytes=None):
        """Yield a local parse path; size-limited reads use a bounded snapshot removed on exit."""
        location = split_native_path(path)
        if location is None:
            if max_bytes is None:
                yield path
                return
            # Parsers may reopen their input or read the entire file. Give them
            # a private bounded snapshot even when the watched file keeps growing.
            with tempfile.TemporaryDirectory(prefix='rokorag-index-content-') as directory:
                temporary = Path(directory) / ('document' + Path(path).suffix)
                digest = hashlib.sha256()
                with open(path, 'rb') as source, temporary.open('wb') as destination:
                    check_size(os.fstat(source.fileno()).st_size, max_bytes)
                    while block := source.read(min(1024 * 1024, max_bytes - destination.tell() + 1)):
                        check_size(destination.tell() + len(block), max_bytes)
                        destination.write(block)
                        digest.update(block)
                    check_size(os.fstat(source.fileno()).st_size, max_bytes)
                if expected_hash and digest.hexdigest() != expected_hash:
                    raise RuntimeError('File changed after hashing. Retry indexing.')
                yield str(temporary)
                # Discard staged chunks if the original outgrew the cap during parsing.
                check_size(Path(path).stat().st_size, max_bytes)
            return
        source_id, relative = location
        metadata = self.stat(path)
        if not metadata.get('exists') or metadata.get('directory'):
            raise NativeStorageError('The Native file is unavailable.')
        if (type(metadata.get('size')) is not int or metadata['size'] < 0 or
                type(metadata.get('modifiedNs')) is not int or
                not isinstance(metadata.get('etag'), str) or
                re.fullmatch(r'[0-9a-f]{64}', metadata['etag']) is None):
            raise NativeStorageError('The Native Agent returned invalid file metadata.')
        check_size(metadata['size'], max_bytes)

        def transferred(count):
            """Enforce the cumulative byte cap across resumed downloads and forward heartbeat progress."""
            check_size(count, max_bytes)
            if progress:
                progress(count)

        with tempfile.TemporaryDirectory(prefix='rokorag-native-content-') as directory:
            temporary = Path(directory) / ('document' + PurePosixPath(relative).suffix)
            with temporary.open('wb') as destination:
                offset = 0
                resumptions = 0
                while offset < metadata['size']:
                    try:
                        transfer = self.client.download_content(source_id, relative, metadata['etag'], destination,
                                                                offset=offset, progress=transferred)
                    except NativeStorageError as error:
                        if max_bytes is not None and error.status == 412:
                            current = self.stat(path)
                            if current.get('exists') and not current.get('directory'):
                                check_size(current['size'], max_bytes)
                        resumed_offset = destination.tell()
                        if resumed_offset <= offset or resumptions >= 2:
                            raise
                        offset = resumed_offset
                        resumptions += 1
                        continue
                    next_offset = transfer.get('next_offset')
                    if (transfer.get('size') != metadata['size'] or type(next_offset) is not int or
                            not offset < next_offset <= metadata['size']):
                        raise NativeStorageError('The Native Agent returned an incomplete binary file response.')
                    offset = next_offset
            if expected_hash and self._file_hash(temporary) != expected_hash:
                raise NativeStorageError('The Native file changed after hashing. Retry indexing.')
            os.utime(temporary, ns=(metadata['modifiedNs'], metadata['modifiedNs']))
            yield str(temporary)
            if max_bytes is not None and expected_hash is not None:
                current = self.stat(path)
                if current.get("exists") is not True or current.get("directory") is not False:
                    raise NativeStorageError("The Native file is unavailable.")
                check_size(current.get("size"), max_bytes)

    @staticmethod
    def _file_hash(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open('rb') as source:
            for block in iter(lambda: source.read(1024 * 1024), b''):
                digest.update(block)
        return digest.hexdigest()


def enroll_source_reference(source_id: str) -> None:
    """Verify the PostgreSQL-owned source exists before enrolling a folder."""
    import psycopg
    from app.core.config import settings
    with psycopg.connect(settings.database_url) as connection:
        row = connection.execute(
            "SELECT 1 FROM crawl.storage_sources WHERE id=%s AND source_type='native_agent' AND is_active",
            (source_id,)).fetchone()
        if row is None:
            raise NativeStorageError('The watched root is not present in RokoRAG configuration.', 409)
