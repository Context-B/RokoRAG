# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Read native discoveries; enqueue only into isolated RabbitMQ/PostgreSQL servers.

Requires an existing rokorag_bulk_stream_test_* database with indexing migrations.
The native container is read-only: it supplies the current configured scope and scan
stream, without creating/changing any application job or file task.
"""
import argparse
import asyncio
import json
from pathlib import Path
import time
import subprocess
import sys
import selectors
import os
import platform
from contextlib import asynccontextmanager
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
from shared.rabbitmq import Publisher
from app.services.scan_consumer import ScanStore, consume_scan


NATIVE_RELAY = r'''
import asyncio, json, os
from pathlib import Path
for item in open('/proc/1/environ','rb').read().split(b'\x00'):
    if item.startswith(b'DATABASE_URL='):
        os.environ['DATABASE_URL']=item.split(b'=',1)[1].decode()
from app.services.bulk_index_job_service import BulkIndexJobService
from app.dataservices.crawl_scope_service import CrawlScopeService
from app.services.file_scanner import FileScanner
from app.services.native_file_service import source_path
from app.services.native_scan_stream import scan_files
async def main():
    scope=CrawlScopeService().get_scope()
    folders=scope.resolved_folders()
    active=[f for f in folders if f.is_active and f.source_type=='native_agent']
    active.sort(key=lambda f: (str(f.source_id),f.relative_path or f.root_path))
    roots=[]
    for folder in active:
        excluded=[other.relative_path or '.' for other in folders
            if other.folder_id != folder.folder_id and other.source_id==folder.source_id
            and FileScanner._is_within(Path(other.root_path),Path(folder.root_path))]
        roots.append({**folder.to_dict(),'root_path':source_path(str(folder.source_id),folder.relative_path or '.'),
                      'excluded_roots':excluded})
    count=0
    async for cursor,path,folder in scan_files({'roots':roots}):
        print(json.dumps([cursor,path,folder]),flush=True)
        count+=1
    print(json.dumps({'completed':True}),flush=True)
asyncio.run(main())
'''


class BenchmarkStore(ScanStore):
    async def observe(self, records):
        # Include actual updates of existing rows, not just zero-row SQL queries.
        # Seeding is also timed, making this more work than normal observations.
        await self.observations.execute(
            "INSERT INTO indexing.documents(file_path,file_name) SELECT p,p FROM unnest(%s::text[]) AS p ON CONFLICT DO NOTHING",
            ([record.event["file_path"] for record in records],))
        await super().observe(records)


async def benchmark(args):
    if not conninfo_to_dict(args.database_url).get("dbname", "").startswith("rokorag_bulk_stream_test_"):
        raise RuntimeError("Benchmark requires an isolated rokorag_bulk_stream_test_* database")
    job_id, scan_id = uuid4(), uuid4()
    async with await psycopg.AsyncConnection.connect(args.database_url) as connection:
        await connection.execute(
            "INSERT INTO indexing.bulk_index_jobs(id,run_number,mode,status,roots,glob_patterns,scan_id,scan_started_at) "
            "VALUES (%s,1,'update','preparing','[]','[]',%s,clock_timestamp())", (job_id, scan_id))
    async def native_source(request, cursor):
        program = NATIVE_RELAY
        process = subprocess.Popen(["docker", "exec", "-i", args.native_container,
            "python", "-c", program], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        completed = False
        try:
            while line := await asyncio.to_thread(process.stdout.readline):
                record = json.loads(line)
                if isinstance(record, dict) and record.get("completed"):
                    completed = True
                else:
                    yield record
            if await asyncio.to_thread(process.wait) or not completed:
                # Only surface the error class here; production file paths stay private.
                raise RuntimeError("Native relay failed; check native service availability")
        finally:
            if process.poll() is None:
                process.terminate()
                await asyncio.to_thread(process.wait)
    server = None
    if args.synthetic_native:
        import grpc
        from rokorag.native.v1 import common_pb2, storage_data_pb2, storage_data_pb2_grpc
        from app.services.native_scan_stream import scan_files
        from app.services.native_file_service import source_path
        source_id = str(uuid4())
        class Fixture(storage_data_pb2_grpc.StorageDataServicer):
            async def ScanFiles(self, request, context):
                for number in range(args.files):
                    path = f"bench/{number:05}.txt"
                    yield storage_data_pb2.ScanFilesResponse(
                        cursor=storage_data_pb2.ScanCursor(root_index=0, relative_path=path),
                        file=storage_data_pb2.FileEntry(entry_kind="file",
                            path=common_pb2.RelativePath(source_id=source_id, value=path)))
                yield storage_data_pb2.ScanFilesResponse(completed=True)
        server = grpc.aio.server()
        storage_data_pb2_grpc.add_StorageDataServicer_to_server(Fixture(), server)
        port = server.add_insecure_port("127.0.0.1:0")
        await server.start()
        async def native_source(request, cursor):
            scan_request = {"roots": [{"source_id": source_id, "source_type": "native_agent",
                "relative_path": "bench", "root_path": source_path(source_id, "bench"),
                "excluded_roots": [], "include_patterns": ["*"], "exclude_patterns": []}]}
            with patch.dict("os.environ", NATIVE_AGENT_GRPC_ADDRESS=f"127.0.0.1:{port}"):
                async for record in scan_files(scan_request, cursor):
                    yield record
    async with Publisher() as client:
        started = time.perf_counter()
        async with BenchmarkStore({'job_id': str(job_id), 'scan_id': str(scan_id)}, args.database_url) as store:
            result = await consume_scan({'job_id': str(job_id), 'scan_id': str(scan_id), 'run_number': 1,
                'force_reindex': False}, client, store, source=native_source, concurrency=args.submission_concurrency)
            state = await store.state()
        elapsed = time.perf_counter() - started
        assert state['complete'] and state['count'] == result['discovered']
        report = {'hardware': {'os': platform.platform(), 'processor': platform.processor(), 'logical_cpus': os.cpu_count()},
                  'files': result['discovered'], 'seconds': round(elapsed, 3),
                  'files_per_second': round(result['discovered'] / elapsed, 2),
                  'native_stream': not args.synthetic_native, 'postgres_observation_updates': True,
                  'rabbitmq_confirmed': True, 'processing_workers': 0,
                  'submission_concurrency': args.submission_concurrency,
                  'target_met': not args.synthetic_native and result['discovered'] >= args.files and result['discovered'] / elapsed >= 200}
        print(json.dumps(report), flush=True)
        if args.report:
            Path(args.report).write_text(json.dumps(report, indent=2) + '\n')
    if server:
        await server.stop(None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("BULK_STREAM_TEST_DATABASE_URL"),
                        required=not os.environ.get("BULK_STREAM_TEST_DATABASE_URL"))
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--native-container")
    source.add_argument("--synthetic-native", action="store_true")
    parser.add_argument("--files", type=int, default=10000)
    parser.add_argument("--submission-concurrency", type=int, default=64)
    parser.add_argument("--report")
    loop_factory = (lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())) if sys.platform == "win32" else None
    asyncio.run(benchmark(parser.parse_args()), loop_factory=loop_factory)
