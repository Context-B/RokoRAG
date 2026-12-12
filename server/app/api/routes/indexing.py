"""Expose audited indexing and parsing operations through the indexing router.

Handlers read and update PostgreSQL, contact parsing and embedding services,
and submit or manage durable indexing jobs for authorized Console callers.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from uuid import UUID
import psycopg
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from psycopg.errors import UniqueViolation

from fastapi import APIRouter, HTTPException, Request

from app.schemas.indexing import BulkIndexFailurePage, BulkIndexJob, IndexScopeRequest
from app.dataservices.crawl_scope_service import CrawlScopeService
from app.dataservices.embedding_profile_service import EmbeddingProfileService
from app.services.bulk_index_job_service import BulkIndexJobService
from app.dataservices.task_service import TaskService
from shared.sync_schedule import SyncSchedule
from app.services.sync_schedule_service import SyncScheduleService
from app.services.docling_ocr_settings import DoclingOcrSettings
from app.services.docling_enrichment_settings import DoclingEnrichmentSettings
from app.services.docling_parsing_settings import DoclingParsingSettings
from app.core.config import settings
from app.api.audited_admin_route import AuditedAdminRoute


router = APIRouter(prefix="/indexing", tags=["indexing"], route_class=AuditedAdminRoute)


class DoclingOcrChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class DoclingEnrichmentChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: StrictBool
    formula: StrictBool


class DoclingParsingChoice(BaseModel):
    """A pipeline update can omit audio to retain an existing preference."""

    model_config = ConfigDict(extra="forbid")
    ocr_enabled: StrictBool
    timeout_seconds: StrictInt = Field(ge=30, le=3600)
    choices: DoclingEnrichmentChoice | None = None
    audio_enabled: StrictBool | None = None


@router.post('/docling/verify-pipeline')
def verify_first_index_pipeline(attempt: UUID | None = None):
    """Check the deployment's active settings against a fixed document and return its profile metadata."""
    from app.services.first_index_probe import verify_pipeline
    try:
        return verify_pipeline(attempt)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.get('/docling/parsing-options')
def get_docling_parsing_options():
    try:
        return DoclingParsingSettings().get()
    except (psycopg.Error, ValueError) as exc:
        raise HTTPException(503, 'Docling parsing settings unavailable.') from exc


@router.put('/docling/parsing-options')
def set_docling_parsing_options(choice: DoclingParsingChoice):
    """Persist permitted preferences together and return the effective settings."""
    try:
        service = DoclingParsingSettings()
        service.save(choice.ocr_enabled, choice.choices.model_dump() if choice.choices is not None else None,
                     choice.timeout_seconds, choice.audio_enabled)
        return service.get()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(503, 'Unable to save Docling parsing settings.') from exc


@router.get('/docling/enrichments')
def get_docling_enrichments():
    try:
        service = DoclingEnrichmentSettings()
        return {'choices': service.choices(), 'gpu_available': service.gpu_available()}
    except (psycopg.Error, ValueError) as exc:
        raise HTTPException(503, 'Docling enrichment settings unavailable.') from exc


@router.get('/docling/model-status')
def get_docling_model_status():
    from shared.docling_models import status
    return status('code-formula')


@router.put('/docling/enrichments')
def set_docling_enrichments(choice: DoclingEnrichmentChoice):
    try:
        service = DoclingEnrichmentSettings()
        service.save(choice.model_dump())
        return {'choices': choice.model_dump(), 'gpu_available': service.gpu_available()}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(503, 'Unable to save Docling enrichment settings.') from exc


@router.get('/docling/ocr')
def get_docling_ocr():
    try:
        service = DoclingOcrSettings()
        saved = service.saved()
        return {'enabled': settings.docling_do_ocr if saved is None else saved, 'saved': saved}
    except (psycopg.Error, ValueError) as exc:
        raise HTTPException(503, 'Docling OCR setting unavailable.') from exc


@router.put('/docling/ocr')
def set_docling_ocr(choice: DoclingOcrChoice):
    try:
        DoclingOcrSettings().save(choice.enabled)
        return {'enabled': choice.enabled, 'saved': choice.enabled}
    except psycopg.Error as exc:
        raise HTTPException(503, 'Unable to save Docling OCR setting.') from exc


@router.get('/activity-progress')
def activity_progress():
    from app.services.activity_progress_service import recent_activity_progress
    return recent_activity_progress()


@router.get("/queue-status")
def queue_status():
    from app.services.queue_status_service import queue_status

    return queue_status()

scope_service = CrawlScopeService()
bulk_jobs = BulkIndexJobService()
embedding_profiles = EmbeddingProfileService()


@router.post('/schedules/preview')
def preview_sync_schedule(config: SyncSchedule):
    return config.preview()


@router.get('/folders/{folder_id}/schedule')
def get_sync_schedule(folder_id: UUID):
    try:
        return SyncScheduleService().get(folder_id)
    except KeyError as exc:
        raise HTTPException(404, 'Watched folder not found.') from exc


@router.post('/folders/{folder_id}/schedule')
def save_sync_schedule(folder_id: UUID, config: SyncSchedule):
    try:
        return SyncScheduleService().save(folder_id, config)
    except KeyError as exc:
        raise HTTPException(404, 'Watched folder not found.') from exc


@router.delete('/folders/{folder_id}/schedule')
def delete_sync_schedule(folder_id: UUID):
    return SyncScheduleService().delete(folder_id)


@router.post("/update-index", response_model=BulkIndexJob)
def update_index(http_request: Request, request: IndexScopeRequest | None = None) -> BulkIndexJob:
    print("Starting durable index update.")
    return _start_bulk_index(force_reindex=False, request=request, audit_context=http_request.state.audit_context)


@router.post("/reindex/full", response_model=BulkIndexJob)
def full_reindex(http_request: Request, request: IndexScopeRequest | None = None) -> BulkIndexJob:
    print("Starting durable forced full re-index.")
    return _start_bulk_index(force_reindex=True, request=request, audit_context=http_request.state.audit_context)


@router.get("/overview")
def indexing_overview():
    return bulk_jobs.overview()


@router.post('/first-index/{folder_id}/{job_id}', response_model=BulkIndexJob)
def first_full_index(request: Request, folder_id: UUID, job_id: UUID):
    """Start or recover the full job reserved by onboarding, scoped to its verified folder."""
    from app.services.index_start_service import IndexStartError, start_index
    with psycopg.connect(settings.database_url) as conn:
        reserved = conn.execute("SELECT 1 FROM indexing.first_index_setup WHERE step='index' "
                                "AND choices->>'folder'=%s AND choices->>'job'=%s",
                                (str(folder_id), str(job_id))).fetchone()
    if not reserved:
        raise HTTPException(409, 'First index selection has changed. Refresh setup.')
    try:
        return start_index(folder_id, force_reindex=True, job_id=job_id, audit_context=request.state.audit_context)
    except IndexStartError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc




@router.post("/clear-completed-counters")
def clear_completed_counters():
    return bulk_jobs.clear_completed_counters()


@router.get("/jobs/latest", response_model=BulkIndexJob | None)
def get_latest_bulk_index_job() -> BulkIndexJob | None:
    return bulk_jobs.latest()


@router.get("/jobs/{job_id}", response_model=BulkIndexJob)
def get_bulk_index_job(job_id: UUID) -> BulkIndexJob:
    return _get_bulk_job(job_id)


@router.get("/jobs/{job_id}/failures", response_model=BulkIndexFailurePage)
def get_bulk_index_failures(
    job_id: UUID,
    limit: int = 50,
    offset: int = 0,
) -> BulkIndexFailurePage:
    _get_bulk_job(job_id)
    return bulk_jobs.failures(job_id, limit=limit, offset=offset)


@router.post("/jobs/{job_id}/cancel", response_model=BulkIndexJob)
def cancel_bulk_index_job(job_id: UUID) -> BulkIndexJob:
    job = _get_bulk_job(job_id)
    if job.status not in {"queued", "preparing", "running", "paused", "backoff", "cancel_requested"}:
        raise HTTPException(status_code=409, detail=f"Job is already {job.status}.")
    bulk_jobs.cancel(job_id)
    return bulk_jobs.get(job_id)


@router.post("/jobs/{job_id}/resume", response_model=BulkIndexJob)
def resume_bulk_index_job(job_id: UUID) -> BulkIndexJob:
    current = _get_bulk_job(job_id)
    try:
        if current.status in ('paused', 'backoff'):
            return bulk_jobs.resume_provider(job_id)
        job = bulk_jobs.resume(job_id)
    except (ValueError, UniqueViolation) as error:
        raise HTTPException(status_code=409, detail="This folder already has an active job or cannot be resumed.") from error
    try:
        TaskService().start_bulk_index(job)
    except Exception as error:
        bulk_jobs.fail(job_id, str(error))
        raise HTTPException(status_code=503, detail=str(error)) from error
    return bulk_jobs.get(job_id)


def _start_bulk_index(
    *, force_reindex: bool, request: IndexScopeRequest | None = None, audit_context=None
) -> BulkIndexJob:
    if not request or not request.folder_id or request.source_id:
        raise HTTPException(status_code=422, detail="Select one watched folder to index.")
    from app.services.index_start_service import start_index, IndexStartError
    try:
        return start_index(request.folder_id, force_reindex=force_reindex,
                           retry_incomplete=request.retry_incomplete,
                           audit_context=audit_context,
                           jobs=bulk_jobs, scopes=scope_service, profiles=embedding_profiles)
    except IndexStartError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc



def _get_bulk_job(job_id: UUID) -> BulkIndexJob:
    try:
        return bulk_jobs.get(job_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Bulk index job was not found.") from error
