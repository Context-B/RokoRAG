# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""One recursive Native stream, with an explicit completion record and resume cursor."""
from __future__ import annotations

import os
import asyncio
from pathlib import Path

import grpc

from app.services.file_scanner import FileScanner
from shared.crawl_rules import global_exclude_patterns
from shared.indexing_config import indexing_config
from app.services.native_file_service import source_path
from app.services.native_storage_service import NativeStorageError, NativeConfigurationPending
from rokorag.native.v1 import common_pb2, storage_data_pb2, storage_data_pb2_grpc


def cursor_key(cursor):
    # Match .NET StringComparer.Ordinal, including supplementary Unicode names.
    return (int(cursor["root_index"]), tuple(
        part.encode("utf-16-be", "surrogatepass") for part in cursor["relative_path"].split("/")))


async def scan_files(request, resume_after=None, *, on_completed=None):
    all_roots = request["roots"]
    local_roots = [root for root in all_roots if root["source_type"] != "native_agent"]
    for index, root in enumerate(local_roots):
        if resume_after and index < resume_after["root_index"]:
            continue
        from app.dataservices.crawl_scope_service import CrawlFolder
        folders, mounts = await asyncio.to_thread(FileScanner._capture_folder_identities,
                                                  (CrawlFolder.from_dict(root),))
        pending = [Path(root["root_path"])]
        while pending:
            path = pending.pop()
            if path.is_symlink() or str(path) in root["excluded_roots"]:
                continue
            if path.is_dir():
                children = await asyncio.to_thread(lambda: sorted(path.iterdir(),
                    key=lambda child: child.name.encode("utf-16-be", "surrogatepass"), reverse=True))
                pending.extend(children)
                continue
            if not path.is_file():
                raise NativeStorageError("A local scan entry became unavailable.")
            cursor = {"root_index": index, "relative_path": path.relative_to(root["root_path"]).as_posix()}
            if resume_after and cursor_key(cursor) <= cursor_key(resume_after):
                continue
            if FileScanner._match_rules(path, tuple(root["include_patterns"]),
                    tuple(root["exclude_patterns"]), Path(root["root_path"])) is not None:
                yield cursor, str(path), root.get("folder_id")
        await asyncio.to_thread(FileScanner._validate_folder_identities, folders, mounts)
    roots = all_roots[len(local_roots):]
    if not roots:
        if on_completed:
            await on_completed()
        return
    native_request = storage_data_pb2.ScanFilesRequest(roots=[
        storage_data_pb2.ScanRoot(
            path=common_pb2.RelativePath(source_id=root["source_id"], value=root["relative_path"] or "."),
            excluded_roots=root["excluded_roots"],
            include_patterns=root["include_patterns"],
            exclude_patterns=[*global_exclude_patterns(), *root["exclude_patterns"]],
        ) for root in roots
    ])
    if resume_after and resume_after["root_index"] >= len(local_roots):
        native_request.resume_after.CopyFrom(storage_data_pb2.ScanCursor(
            root_index=resume_after["root_index"] - len(local_roots),
            relative_path=resume_after["relative_path"]))
    address = os.environ.get("NATIVE_AGENT_GRPC_ADDRESS", "127.0.0.1:7445")
    options = (("grpc.default_authority", "localhost"),) if address.startswith("unix:") else ()
    completed = False
    previous = resume_after
    async with grpc.aio.insecure_channel(address, options=options) as channel:
        responses = storage_data_pb2_grpc.StorageDataStub(channel).ScanFiles(
            native_request, timeout=float(os.environ.get("NATIVE_AGENT_INVENTORY_TIMEOUT_SECONDS", "1800"))
        ).__aiter__()
        response_timeout = indexing_config()['scan_response_timeout_seconds']
        while True:
            try:
                response = await asyncio.wait_for(anext(responses), response_timeout)
            except StopAsyncIteration:
                break
            except grpc.aio.AioRpcError as error:
                if (error.code() == grpc.StatusCode.FAILED_PRECONDITION
                        and error.details() == 'Native root configuration is required.'):
                    raise NativeConfigurationPending('Waiting for Native configuration recovery.') from None
                if (error.code() == grpc.StatusCode.UNAVAILABLE
                        and error.details() != 'Native traversal did not complete.'):
                    raise NativeConfigurationPending('Waiting for Native connectivity or recovery.') from None
                raise
            except asyncio.TimeoutError as error:
                raise TimeoutError(f'Native Agent scan did not respond within {response_timeout} seconds') from error
            if completed:
                raise NativeStorageError("Native sent data after scan completion.")
            if response.WhichOneof("result") == "completed" and response.completed:
                completed = True
                if on_completed:
                    await on_completed()
                continue
            if response.WhichOneof("result") != "file" or not response.HasField("cursor"):
                raise NativeStorageError("Native returned an invalid scan record.")
            cursor = {"root_index": response.cursor.root_index + len(local_roots),
                      "relative_path": response.cursor.relative_path}
            if cursor["root_index"] >= len(all_roots) or (previous and cursor_key(cursor) <= cursor_key(previous)):
                raise NativeStorageError("Native scan ordering was violated.")
            previous = cursor
            root = all_roots[cursor["root_index"]]
            entry = response.file
            if entry.path.source_id != root["source_id"] or entry.path.value != cursor["relative_path"]:
                raise NativeStorageError("Native returned a mismatched scan path.")
            path = source_path(entry.path.source_id, entry.path.value)
            if entry.entry_kind != "file" or not FileScanner._is_within(Path(path), Path(root["root_path"])):
                raise NativeStorageError("Native returned a file outside the requested root.")
            yield cursor, path, root.get("folder_id")
    if not completed:
        raise NativeStorageError("Native stream ended without successful traversal completion.")
