"""Track folder indexing runs, durable receipts and progress in PostgreSQL.

BulkIndexJobService creates and controls scans and records file outcomes.
Completing a job also emits an audit event through Native.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
import json
from pathlib import Path
from uuid import UUID, uuid4, uuid5

from contextlib import contextmanager

import psycopg

from app.core.config import settings
from app.dataservices.crawl_scope_service import CrawlFolder, CrawlScope
from app.schemas.indexing import BulkIndexFailure, BulkIndexFailurePage, BulkIndexJob
from app.services.file_scanner import FileScanner, FullScanUnavailableError


class BulkIndexJobService:
    """Persist job state using a supplied session or a connection opened for each transaction."""

    def __init__(self, database_url: str | None = None, connection=None, *, receipt_completion=None) -> None:
        """Let callers with an outer transaction defer receipt completion notifications until commit."""
        self.database_url = database_url or settings.database_url
        self.connection = connection
        self.receipt_completion = receipt_completion

    @contextmanager
    def _connect(self):
        if self.connection is not None:
            with self.connection.transaction():
                yield self.connection
        else:
            with psycopg.connect(self.database_url) as connection:
                yield connection


    def create(
        self,
        scope: CrawlScope,
        *,
        force_reindex: bool,
        job_id: UUID | None = None,
        folder_id: UUID | None = None,
        retry_incomplete: bool = False,
        audit_context=None,
    ) -> BulkIndexJob:
        job_id = job_id or uuid4()
        mode = "force" if force_reindex else "update"
        workflow_id = self.workflow_id(job_id, 1)
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO indexing.bulk_index_jobs (
                        id, workflow_id, mode, status, roots, glob_patterns,
                        folder_scopes, folder_id, retry_incomplete, audit_context
                    )
                    VALUES (%s, %s, %s, 'queued', %s::jsonb, %s::jsonb, %s::jsonb, %s, %s, %s::jsonb)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (
                        job_id,
                        workflow_id,
                        mode,
                        _json_array(scope.roots),
                        _json_array(scope.glob_patterns or ["*"]),
                        json.dumps(
                            [folder.to_dict() for folder in scope.resolved_folders()]
                        ),
                        folder_id,
                        retry_incomplete,
                        json.dumps(audit_context.snapshot()) if audit_context else None,
                    ),
                )
        return self.get(job_id)

    def get(self, job_id: UUID) -> BulkIndexJob:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, workflow_id, run_number, mode,
                           CASE WHEN provider_paused AND status IN ('queued','preparing','running') THEN 'paused'
                                WHEN retry_after_at > now() AND status IN ('queued','preparing','running') THEN 'backoff' ELSE status END,
                           discovered_count, upsert_count + delete_count,
                           completed_count, indexed_count, unchanged_count,
                           unsupported_count, deleted_count, failed_count,
                           error_message, traversal_completed_at, discovery_completed_at, folder_id,
                           no_text_count, skipped_count, retry_incomplete, retry_epoch, phase, new_count
                    FROM indexing.bulk_index_jobs
                    WHERE id = %s
                    """,
                    (job_id,),
                )
                row = cursor.fetchone()
        if row is None:
            raise KeyError(str(job_id))
        return BulkIndexJob(
            job_id=row[0],
            workflow_id=row[1],
            run_number=int(row[2]),
            mode=row[3],
            status=row[4],
            discovered=int(row[5]),
            queued=int(row[6]),
            completed=int(row[7]),
            indexed=int(row[8]),
            unchanged=int(row[9]),
            unsupported=int(row[10]),
            deleted=int(row[11]),
            failed=int(row[12]),
            error=row[13],
            traversal_completed_at=row[14],
            discovery_completed_at=row[15],
            folder_id=row[16],
            no_text=int(row[17]),
            skipped=int(row[18]),
            retry_incomplete=bool(row[19]),
            retry_epoch=int(row[20]),
            phase=row[21],
            new_files=int(row[22]),
        )

    def clear_completed_counters(self) -> dict:
        with self._connect() as connection:
            result = connection.execute(
                "UPDATE indexing.bulk_index_jobs SET counters_cleared=true "
                "WHERE status IN ('completed','failed','cancelled') AND NOT counters_cleared")
            return {'cleared': result.rowcount}

    def overview(self) -> dict:
        from datetime import datetime, timezone
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT f.id, f.folder_path, f.is_active AND s.is_active, s.display_name, "
                "to_jsonb(j), to_jsonb(schedule), s.id, f.is_active FROM crawl.folders f JOIN crawl.storage_sources s ON s.id=f.source_id "
                "LEFT JOIN indexing.sync_schedules schedule ON schedule.folder_id=f.id "
                "LEFT JOIN LATERAL (SELECT * FROM indexing.bulk_index_jobs b WHERE b.folder_id=f.id "
                "ORDER BY created_at DESC,id DESC LIMIT 1) j ON true "
                "ORDER BY s.display_name,s.id,f.folder_path,f.id").fetchall()
        totals = dict.fromkeys(('discovered','queued','completed','indexed','unchanged','no_text','skipped','unsupported','deleted','failed'),0)
        folders = []
        for identifier, path, active, source_name, raw, schedule, source_id, folder_enabled in rows:
            if schedule:
                from datetime import datetime
                from zoneinfo import ZoneInfo
                from shared.sync_schedule import SyncSchedule
                schedule['summary']=SyncSchedule.model_construct(**schedule['config']).summary()
                schedule['next_run_at']=datetime.fromisoformat(schedule['next_run_at']).astimezone(
                    ZoneInfo(schedule['config']['timezone'])).isoformat()
            job = None
            cleared = bool(raw and raw['counters_cleared'])
            if raw and not cleared:
                job = BulkIndexJob(job_id=raw['id'], folder_id=identifier, workflow_id=raw['workflow_id'],
                    run_number=raw['run_number'], mode=raw['mode'],
                    status=('paused' if raw.get('provider_paused') else
                            'backoff' if raw.get('retry_after_at') and datetime.fromisoformat(raw['retry_after_at']) > datetime.now(timezone.utc)
                            else raw['status']) if raw['status'] in ('queued','preparing','running') else raw['status'],
                    discovered=raw['discovered_count'], queued=raw['upsert_count']+raw['delete_count'],
                    completed=raw['completed_count'], indexed=raw['indexed_count'], unchanged=raw['unchanged_count'],
                    no_text=raw['no_text_count'], skipped=raw['skipped_count'],
                    unsupported=raw['unsupported_count'], deleted=raw['deleted_count'], failed=raw['failed_count'],
                    phase=raw.get('phase','scanning'),new_files=raw.get('new_count',0),error=raw['error_message'], traversal_completed_at=raw['traversal_completed_at'],
                    discovery_completed_at=raw['discovery_completed_at']).model_dump(mode='json')
                for key in totals:
                    totals[key] += job[key]
            folders.append(dict(folder_id=str(identifier), folder_path=path, is_active=active,
                                folder_enabled=folder_enabled, source_id=str(source_id),
                                source_name=source_name, job=job, counters_cleared=cleared, schedule=schedule))
        return {'folders':folders, 'totals':totals}

    def latest(self) -> BulkIndexJob | None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id
                    FROM indexing.bulk_index_jobs
                    ORDER BY created_at DESC, id DESC
                    LIMIT 1
                    """
                )
                row = cursor.fetchone()
        return self.get(row[0]) if row else None

    def failures(self, job_id: UUID, *, limit: int = 50, offset: int = 0) -> BulkIndexFailurePage:
        """Return the bounded diagnostic sample stored on the job."""
        page_limit, page_offset = min(100, max(1, limit)), max(0, offset)
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT failure_samples, failed_count + unsupported_count "
                    "FROM indexing.bulk_index_jobs WHERE id=%s",
                    (job_id,),
                )
                row = cursor.fetchone()
        if row is None:
            raise KeyError(str(job_id))
        samples = row[0]
        return BulkIndexFailurePage(
            job_id=job_id, total=int(row[1]), limit=page_limit, offset=page_offset,
            items=[
                BulkIndexFailure(item_id=index + 1, **value)
                for index, value in enumerate(samples)
                if page_offset <= index < page_offset + page_limit
            ],
        )

    def prepare_scan(self, job_id: UUID) -> dict:
        from app.services.native_file_service import source_path
        job = self.get(job_id)
        scope, force = self._load_scope(job_id)
        folders = scope.resolved_folders()
        active = [folder for folder in folders if folder.is_active]
        if not active:
            raise FullScanUnavailableError("A full scan requires an active watched folder.")
        active.sort(key=lambda folder: (folder.source_type == "native_agent", str(folder.source_id or ""),
                                        folder.relative_path or folder.root_path))
        scan_id = uuid5(job_id, f"scan\\0{job.run_number}")
        self._begin_discovery(job_id, scan_id, job.run_number)
        roots = []
        for folder in active:
            native = folder.source_type == "native_agent"
            root_path = source_path(str(folder.source_id), folder.relative_path or ".") if native else folder.root_path
            excluded = [
                other.relative_path or "." if native else other.root_path
                for other in folders if other.folder_id != folder.folder_id
                and other.source_id == folder.source_id
                and FileScanner._is_within(Path(other.root_path), Path(folder.root_path))
            ]
            roots.append({**folder.to_dict(), "root_path": root_path, "excluded_roots": excluded})
        return {"job_id": str(job_id), "run_number": job.run_number, "scan_id": str(scan_id),
                "roots": roots, "force_reindex": force, "retry_incomplete": job.retry_incomplete}

    def check_scan_deletes(self, request: dict, heartbeat=None) -> dict[str, int]:
        from app.services.native_file_service import NativeFileService, split_native_path
        from shared.rabbitmq import TaskPublisher
        job_id, scan_id = UUID(request["job_id"]), UUID(request["scan_id"])
        job = self.get(job_id)
        roots = [root["root_path"] for root in request["roots"]]
        folder_ids = [UUID(root["folder_id"]) for root in request["roots"] if root.get("folder_id")]
        discovered = int(request["discovered"])
        submitted = discovered
        starter = TaskPublisher()
        progress_connection = psycopg.connect(self.database_url, autocommit=True)
        progress_cursor = progress_connection.cursor()
        try:
            progress_cursor.execute(
                "UPDATE indexing.bulk_index_jobs SET updated_at=now() "
                "WHERE id=%s AND scan_id=%s AND status='preparing' "
                "AND traversal_completed_at IS NOT NULL AND discovery_completed_at IS NOT NULL",
                (job_id, scan_id),
            )
            if progress_cursor.rowcount != 1:
                return {"queued": job.queued, "discovered": job.discovered}
            deleted = 0
            native_files = NativeFileService()
            with self._connect() as connection:
                with connection.cursor(name=f"stream_reverse_{str(scan_id).replace('-', '')}") as documents:
                    documents.execute(
                        """
                        SELECT document.file_path, document.folder_id
                        FROM indexing.documents AS document
                        WHERE document.folder_id = ANY(%s)
                          AND document.created_at < (
                              SELECT scan_started_at FROM indexing.bulk_index_jobs
                              WHERE id=%s AND scan_id=%s
                                AND traversal_completed_at IS NOT NULL
                          )
                          AND (document.last_discovered_at IS NULL OR document.last_discovered_at < (
                              SELECT scan_started_at FROM indexing.bulk_index_jobs WHERE id=%s
                          ))
                        ORDER BY document.file_path
                        """,
                        (list(folder_ids), job_id, scan_id, job_id),
                    )
                    while rows := documents.fetchmany(500):
                        for stored_path, folder_id in rows:
                            if heartbeat:
                                heartbeat(discovered + deleted)
                            if self.control_status(job_id) == "cancel_requested":
                                return {"queued": submitted, "discovered": discovered}
                            path = str(stored_path)
                            if not any(FileScanner._is_within(Path(path), Path(root)) for root in roots):
                                continue
                            native = split_native_path(path)
                            if native:
                                if native_files.is_file(path):
                                    continue
                            elif Path(path).is_file():
                                continue
                            if self.control_status(job_id) == "cancel_requested":
                                return {"queued": submitted, "discovered": discovered}
                            starter.start_file_change(self._task(
                                job_id, job.run_number, scan_id, path, "delete", folder_id, False
                            ))
                            submitted += 1
                            deleted += 1
                            self._discovery_progress(
                                progress_cursor, job_id, scan_id, discovered, deleted
                            )
                            if heartbeat:
                                heartbeat(discovered + deleted)
            self._finish_stream_discovery(job_id, scan_id, discovered, deleted)
            return {"queued": submitted, "discovered": discovered}
        finally:
            progress_cursor.close()
            progress_connection.close()
            starter.close()

    @staticmethod
    def _task(job_id, run_number, scan_id, path, operation, folder_id, force):
        return {
            "message_id": str(uuid5(scan_id, f"{operation}\0{path}")),
            "bulk_job_id": str(job_id),
            "bulk_run_number": run_number,
            "bulk_scan_id": str(scan_id),
            "operation": operation,
            "file_path": path,
            "folder_id": str(folder_id) if folder_id else None,
            "force_reindex": force,
        }

    @staticmethod
    def _discovery_progress(cursor, job_id, scan_id, discovered, deleted):
        cursor.execute(
            "UPDATE indexing.bulk_index_jobs SET discovered_count=%s, "
            "upsert_count=%s, delete_count=%s, updated_at=now() "
            "WHERE id=%s AND scan_id=%s AND status='preparing'",
            (discovered, discovered, deleted, job_id, scan_id),
        )

    def _finish_stream_discovery(self, job_id, scan_id, discovered, deleted):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE indexing.bulk_index_jobs SET status='running', "
                    "discovered_count=%s, upsert_count=%s, delete_count=%s, updated_at=now() "
                    "WHERE id=%s AND scan_id=%s AND status='preparing' "
                    "AND traversal_completed_at IS NOT NULL AND discovery_completed_at IS NOT NULL",
                    (discovered, discovered, deleted, job_id, scan_id),
                )

                completed = self._complete_ready(connection, job_id)
        self.record_completion(completed)

    def _begin_discovery(self, job_id: UUID, scan_id: UUID, run_number: int) -> bool:
        """Initialize a job run once; the scan consumer resumes its cursor."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE indexing.bulk_index_jobs
                    SET status='preparing', phase='scanning', scan_id=%s, scan_started_at=clock_timestamp(),
                        traversal_completed_at=NULL, discovery_completed_at=NULL,
                        scan_checkpoint=NULL, checkpoint_count=0,
                        failure_samples='[]'::jsonb,
                        discovered_count=0, upsert_count=0, delete_count=0, new_count=0,
                        completed_count=0, indexed_count=0, unchanged_count=0,
                        no_text_count=0, skipped_count=0,
                        unsupported_count=0, deleted_count=0, failed_count=0,
                        started_at=COALESCE(started_at, now()),
                        error_message=NULL, updated_at=now()
                    WHERE id=%s AND run_number=%s AND status IN ('queued', 'preparing')
                      AND scan_id IS DISTINCT FROM %s
                    """,
                    (scan_id, job_id, run_number, scan_id),
                )
                return cursor.rowcount == 1

    def get_message_result(self, event: dict) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT file_path, result FROM indexing.file_task_results WHERE message_id=%s",
                (UUID(event["message_id"]),)).fetchone()
        if row is not None and row[0] != event["file_path"]:
            raise ValueError("Message identity was reused for another file")
        return row[1] if row else None

    def record_message_result(self, event: dict, result: dict) -> dict:
        """Receipt insertion and aggregate accounting commit together, exactly once."""
        job_id = UUID(event["bulk_job_id"]) if event.get("bulk_job_id") else None
        scan_id = UUID(event["bulk_scan_id"]) if event.get("bulk_scan_id") else None
        status = result.get("status", "completed")
        sample = []
        if status in {"failed", "unsupported"}:
            sample = [{"operation": "delete" if event["operation"] == "delete" else "upsert",
                       "file_path": event["file_path"], "disposition": status,
                       "error": str(result.get("error") or "No configured parser supports this file type.")[:4000]}]
        with self._connect() as connection:
            inserted = connection.execute(
                "INSERT INTO indexing.file_task_results(message_id,file_path,job_id,scan_id,result) "
                "VALUES (%s,%s,%s,%s,%s::jsonb) ON CONFLICT (message_id) DO NOTHING RETURNING message_id",
                (UUID(event["message_id"]), event["file_path"], job_id, scan_id, json.dumps(result))).fetchone()
            if inserted and job_id:
                connection.execute(
                    "UPDATE indexing.bulk_index_jobs SET completed_count=completed_count+1, "
                    "indexed_count=indexed_count+%s, unchanged_count=unchanged_count+%s, "
                    "no_text_count=no_text_count+%s, skipped_count=skipped_count+%s, "
                    "unsupported_count=unsupported_count+%s, deleted_count=deleted_count+%s, failed_count=failed_count+%s, "
                    "failure_samples=CASE WHEN jsonb_array_length(failure_samples)<100 THEN failure_samples || %s::jsonb "
                    "ELSE failure_samples END, updated_at=now() "
                    "WHERE id=%s AND scan_id=%s AND status IN ('preparing','running')",
                    (int(status == "indexed"), int(status == "unchanged"),
                     int(status == "skipped" and result.get('reason') == 'no_text'),
                     int(status == "skipped" and result.get('reason') != 'no_text'), int(status == "unsupported"),
                     int(status == "deleted"), int(status == "failed"), json.dumps(sample), job_id, scan_id))
            completed = self._complete_ready(connection, job_id) if job_id else None
        if completed:
            (self.receipt_completion or self.record_completion)(completed)
        return result

    @staticmethod
    def _complete_ready(connection, job_id):
        return connection.execute("UPDATE indexing.bulk_index_jobs SET status=CASE WHEN failed_count>0 THEN 'failed' ELSE 'completed' END, completed_at=now(),updated_at=now() WHERE id=%s AND status='running' AND NOT provider_paused AND completed_count>=upsert_count+delete_count AND discovery_completed_at IS NOT NULL RETURNING id,status,audit_context", (job_id,)).fetchone()

    @staticmethod
    def record_completion(row):
        if row:
            if isinstance(row, dict):
                row = (row['id'], row['status'], row['audit_context'])
            from shared.audit_context import AuditContext
            from shared.audit_operations import record_sync
            context = AuditContext(**row[2]) if row[2] else AuditContext.unavailable()
            record_sync(context, 'index.complete', 'succeeded' if row[1] == 'completed' else 'failed',
                        'COMPLETED' if row[1] == 'completed' else 'JOB_FAILED', str(row[0]), required=False)

    def pause_provider(self, job_id: UUID, run_number: int, error: str, epoch: int | None = None) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE indexing.bulk_index_jobs SET provider_paused=true, error_message=%s, updated_at=now() "
                "WHERE id=%s AND run_number=%s AND status IN ('queued','preparing','running') AND NOT provider_paused "
                "AND (%s::bigint IS NULL OR retry_epoch=%s)",
                (error[:4000], job_id, run_number, epoch, epoch))

    def resume_provider(self, job_id: UUID) -> BulkIndexJob:
        with self._connect() as connection:
            result = connection.execute(
                "UPDATE indexing.bulk_index_jobs SET provider_paused=false, retry_after_at=NULL, "
                "retry_epoch=retry_epoch+1, error_message=NULL, updated_at=now() "
                "WHERE id=%s AND (provider_paused OR retry_after_at IS NOT NULL) "
                "AND status IN ('queued','preparing','running')", (job_id,))
            if result.rowcount != 1:
                raise ValueError('This batch is no longer paused or backing off.')
            completed = self._complete_ready(connection, job_id)
        self.record_completion(completed)
        return self.get(job_id)

    def backoff(self, job_id: UUID, run_number: int, epoch: int, seconds: float) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE indexing.bulk_index_jobs SET retry_after_at=GREATEST(retry_after_at, "
                "now() + %s * interval '1 second'), updated_at=now() "
                "WHERE id=%s AND run_number=%s AND retry_epoch=%s "
                "AND status IN ('queued','preparing','running') AND NOT provider_paused",
                (seconds, job_id, run_number, epoch))

    def control_status(self, job_id: UUID) -> str:
        return self.get(job_id).status

    def fail_scan(self, job_id: UUID, run_number: int, error: str) -> None:
        """Finish the exhausted delivery without overwriting cancellation or a newer run."""
        with self._connect() as connection:
            completed = connection.execute(
                "UPDATE indexing.bulk_index_jobs SET "
                "status=CASE WHEN status='cancel_requested' THEN 'cancelled' ELSE 'failed' END, "
                "error_message=CASE WHEN status='cancel_requested' THEN NULL ELSE %s END, "
                "completed_at=now(), updated_at=now() "
                "WHERE id=%s AND run_number=%s AND status IN ('queued','preparing','cancel_requested') RETURNING id,status,audit_context",
                (error[:4000], job_id, run_number)).fetchone()
        self.record_completion(completed)

    def fail(self, job_id: UUID, error: str) -> BulkIndexJob:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE indexing.bulk_index_jobs
                    SET status = 'failed', error_message = %s,
                        completed_at = now(), updated_at = now()
                    WHERE id = %s
                    RETURNING id,status,audit_context
                    """,
                    (error[:4000], job_id),
                )
                completed = cursor.fetchone()
        self.record_completion(completed)
        return self.get(job_id)

    def cancel(self, job_id: UUID) -> BulkIndexJob:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE indexing.bulk_index_jobs
                    SET status = 'cancelled', completed_at = now(), updated_at = now()
                    WHERE id = %s
                    """,
                    (job_id,),
                )
                cursor.execute(
                    "UPDATE indexing.activity_progress SET stage='Cancelled', updated_at=now(), finished_at=now() "
                    "WHERE bulk_job_id=%s AND finished_at IS NULL",
                    (job_id,),
                )
        return self.get(job_id)

    def resume(self, job_id: UUID) -> BulkIndexJob:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE indexing.bulk_index_jobs
                    SET run_number = run_number + 1,
                        workflow_id = 'bulk-index-' || id || '-' || (run_number + 1),
                        status = 'queued', provider_paused=false, retry_after_at=NULL, retry_epoch=retry_epoch+1,
                        failed_count = 0, error_message = NULL,
                        completed_at = NULL, updated_at = now(), counters_cleared = false
                    WHERE id = %s AND status IN ('cancelled', 'failed')
                    """,
                    (job_id,),
                )
                if cursor.rowcount != 1:
                    raise ValueError("Only cancelled or failed bulk jobs can be resumed.")
        return self.get(job_id)

    @staticmethod
    def workflow_id(job_id: UUID, run_number: int) -> str:
        return f"bulk-index-{job_id}-{run_number}"

    def _load_scope(self, job_id: UUID) -> tuple[CrawlScope, bool]:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT roots, glob_patterns, mode, folder_scopes
                    FROM indexing.bulk_index_jobs WHERE id = %s
                    """,
                    (job_id,),
                )
                row = cursor.fetchone()
        if row is None:
            raise KeyError(str(job_id))
        return (
            CrawlScope(
                roots=list(row[0]),
                glob_patterns=list(row[1]),
                source="bulk_index_job",
                folders=[CrawlFolder.from_dict(value) for value in row[3]],
            ),
            row[2] == "force",
        )


def _json_array(values: list[str]) -> str:
    import json

    return json.dumps(values)
