# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import asyncio
import grpc
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from app.services.native_scan_stream import scan_files
from app.services.native_file_service import source_path
from app.services.native_storage_service import NativeStorageError, NativeConfigurationPending
from rokorag.native.v1 import common_pb2, storage_data_pb2 as pb


class NativeScanStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_configuration_and_transport_waits_are_distinct_from_traversal_failure(self):
        """
        GIVEN the native scan stream fixtures used by this case.
        WHEN grpc.aio.AioRpcError() runs.
        THEN configuration and transport waits are distinct from traversal failure.
        """
        for code, detail, expected in (
            (grpc.StatusCode.FAILED_PRECONDITION, 'Native root configuration is required.', NativeConfigurationPending),
            (grpc.StatusCode.UNAVAILABLE, 'connection refused', NativeConfigurationPending),
            (grpc.StatusCode.UNAVAILABLE, 'Native traversal did not complete.', grpc.aio.AioRpcError),
        ):
            async def stream(*args, **kwargs):
                raise grpc.aio.AioRpcError(code, (), (), detail)
                yield
            stub = Mock()
            stub.ScanFiles.side_effect = stream
            with self.subTest(detail=detail), \
                    patch('app.services.native_scan_stream.grpc.aio.insecure_channel', return_value=AsyncMock()), \
                    patch('app.services.native_scan_stream.storage_data_pb2_grpc.StorageDataStub', return_value=stub):
                with self.assertRaises(expected):
                    [record async for record in scan_files(self.request)]

    def setUp(self):
        self.source = str(uuid4())
        self.request = {"roots": [{"source_id": self.source, "source_type": "native_agent",
            "relative_path": "JigWeb", "root_path": source_path(self.source, "JigWeb"),
            "include_patterns": ["*"], "exclude_patterns": [], "excluded_roots": [], "folder_id": str(uuid4())}]}

    def entry(self, name):
        path = "JigWeb/" + name
        return pb.ScanFilesResponse(cursor=pb.ScanCursor(root_index=0, relative_path=path),
            file=pb.FileEntry(path=common_pb2.RelativePath(source_id=self.source, value=path), entry_kind="file"))

    async def collect(self, responses, resume=None):
        async def stream(*args, **kwargs):
            for response in responses:
                yield response
        stub = Mock()
        stub.ScanFiles.side_effect = stream
        with (patch("app.services.native_scan_stream.grpc.aio.insecure_channel", return_value=AsyncMock()),
              patch("app.services.native_scan_stream.storage_data_pb2_grpc.StorageDataStub", return_value=stub)):
            records = [record async for record in scan_files(self.request, resume)]
        return records, stub.ScanFiles.call_args.args[0]

    async def test_resume_is_sent_to_native_and_success_requires_completion_record(self):
        """
        GIVEN the native scan stream case configured with resume.
        WHEN self.collect() runs.
        THEN resume is sent to native and success requires completion record.
        """
        self.request["roots"][0]["include_patterns"] = ["*.pdf"]
        self.request["roots"][0]["exclude_patterns"] = ["cache/**"]
        resume = {"root_index": 0, "relative_path": "JigWeb/deleted-checkpoint.txt"}
        records, request = await self.collect([self.entry("z.pdf"), pb.ScanFilesResponse(completed=True)], resume)
        self.assertEqual(request.resume_after.relative_path, resume["relative_path"])
        self.assertEqual(list(request.roots[0].include_patterns), ["*.pdf"])
        self.assertEqual(list(request.roots[0].exclude_patterns), ["~$*", "cache/**"])
        self.assertEqual(records[0][1], source_path(self.source, "JigWeb/z.pdf"))
        with self.assertRaisesRegex(NativeStorageError, "without successful"):
            await self.collect([self.entry("z.txt")])

    async def test_out_of_order_entries_and_files_after_completion_are_rejected(self):
        """
        GIVEN the native scan stream fixtures used by this case.
        WHEN self.collect() runs.
        THEN out of order entries and files after completion are rejected.
        """
        with self.assertRaisesRegex(NativeStorageError, "ordering"):
            await self.collect([self.entry("z.txt"), self.entry("a.txt")])
        with self.assertRaisesRegex(NativeStorageError, "after scan completion"):
            await self.collect([pb.ScanFilesResponse(completed=True), self.entry("z.txt")])

    async def test_silent_native_stream_times_out_and_is_cancelled(self):
        """
        GIVEN the native scan stream case configured with cancelled.
        WHEN pb.ScanFilesResponse() runs.
        THEN silent native stream times out and is cancelled.
        """
        cancelled=asyncio.Event()
        async def stalled(*args,**kwargs):
            try:
                await asyncio.Event().wait()
                yield pb.ScanFilesResponse(completed=True)
            finally:
                cancelled.set()
        stub=Mock()
        stub.ScanFiles.side_effect=stalled
        completed=AsyncMock()
        with patch("app.services.native_scan_stream.grpc.aio.insecure_channel",return_value=AsyncMock()), \
             patch("app.services.native_scan_stream.storage_data_pb2_grpc.StorageDataStub",return_value=stub), \
             patch("app.services.native_scan_stream.indexing_config",return_value={'scan_response_timeout_seconds':0.01}):
            with self.assertRaisesRegex(TimeoutError,'Native Agent scan did not respond'):
                _=[r async for r in scan_files(self.request,on_completed=completed)]
        self.assertTrue(cancelled.is_set())
        completed.assert_not_awaited()

    async def test_consumer_backpressure_does_not_use_native_response_timeout(self):
        """
        GIVEN the native scan stream case configured with stub.
        WHEN scan_files() runs.
        THEN consumer backpressure does not use native response timeout.
        """
        async def stream(*args,**kwargs):
            yield self.entry('a.txt')
            yield self.entry('b.txt')
            yield pb.ScanFilesResponse(completed=True)
        stub=Mock()
        stub.ScanFiles.side_effect=stream
        with patch("app.services.native_scan_stream.grpc.aio.insecure_channel",return_value=AsyncMock()), \
             patch("app.services.native_scan_stream.storage_data_pb2_grpc.StorageDataStub",return_value=stub), \
             patch("app.services.native_scan_stream.indexing_config",return_value={'scan_response_timeout_seconds':0.01}):
            records=[]
            async for record in scan_files(self.request):
                await asyncio.sleep(0.02)
                records.append(record)
        self.assertEqual(len(records),2)

    async def test_real_grpc_call_is_cancelled_when_native_stops_responding(self):
        """
        GIVEN the native scan stream scenario where native stops responding.
        WHEN server.start() runs.
        THEN real grpc call is cancelled when native stops responding.
        """
        import grpc
        import os
        from rokorag.native.v1 import storage_data_pb2_grpc
        cancelled=asyncio.Event()
        class SilentNative(storage_data_pb2_grpc.StorageDataServicer):
            async def ScanFiles(self, request, context):
                try:
                    await asyncio.Event().wait()
                    yield pb.ScanFilesResponse(completed=True)
                finally:
                    cancelled.set()
        server=grpc.aio.server()
        storage_data_pb2_grpc.add_StorageDataServicer_to_server(SilentNative(),server)
        port=server.add_insecure_port('127.0.0.1:0')
        await server.start()
        try:
            with patch.dict(os.environ,{'NATIVE_AGENT_GRPC_ADDRESS':f'127.0.0.1:{port}'}), \
                 patch('app.services.native_scan_stream.indexing_config',return_value={'scan_response_timeout_seconds':0.1}):
                with self.assertRaisesRegex(TimeoutError,'Native Agent scan did not respond'):
                    _=[record async for record in scan_files(self.request)]
            await asyncio.wait_for(cancelled.wait(),1)
        finally:
            await server.stop(0)
