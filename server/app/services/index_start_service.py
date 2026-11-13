# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from psycopg.errors import UniqueViolation
from app.dataservices.crawl_scope_service import CrawlScopeService
from app.dataservices.embedding_profile_service import EmbeddingProfileService
from app.dataservices.task_service import TaskService
from app.services.bulk_index_job_service import BulkIndexJobService


class IndexStartError(RuntimeError):
    def __init__(self, message, status_code=409):
        super().__init__(message)
        self.status_code=status_code


def start_index(folder_id, *, force_reindex=False, retry_incomplete=False, jobs=None, scopes=None, profiles=None, audit_context=None):
    from shared.audit_context import AuditContext
    from shared.audit_operations import record_sync
    context = audit_context or AuditContext.system()
    jobs=jobs or BulkIndexJobService()
    scopes=scopes or CrawlScopeService()
    profiles=profiles or EmbeddingProfileService()
    scope=scopes.get_scope(folder_id=folder_id)
    if not scope.roots:
        raise IndexStartError('Add and activate at least one watched folder before starting an index operation.')
    try:
        profiles.get_active_profile()
    except RuntimeError as exc:
        raise IndexStartError('Configure and activate a default embedding profile before starting an index operation.') from exc
    try:
        record_sync(context, 'index.start', 'attempt', 'REQUESTED', str(folder_id))
        job=jobs.create(scope,force_reindex=force_reindex,folder_id=folder_id,retry_incomplete=retry_incomplete,
                        audit_context=context)
    except UniqueViolation as exc:
        raise IndexStartError('This watched folder already has an active indexing job.') from exc
    try:
        TaskService().start_bulk_index(job)
    except Exception as exc:
        jobs.fail(job.job_id,str(exc))
        raise IndexStartError(str(exc),503) from exc
    return jobs.get(job.job_id)
