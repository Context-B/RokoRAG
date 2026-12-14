"""Run one file event through parsing and embedding, preserving durable retry state.

run_file reads the source, contacts the configured providers and records results
in PostgreSQL. Broker deliveries remain pending while recoverable work is retried.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
from shared.file_size_policy import BYTES_PER_MB, FileTooLarge, check_size, read_limit_mb
from shared.docling_audio import AUDIO_EXTENSIONS, audio_enabled
from shared.embedding_defaults import default_embedding_batch_size
import logging
import random
import threading
from time import monotonic
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead, BadStatusLine
from socket import gaierror
from contextlib import closing, contextmanager
from uuid import UUID, uuid4
from urllib.error import HTTPError, URLError

import grpc
import psycopg
from psycopg.types.json import Jsonb

from app.core.config import settings
from app.dataservices.docling_api_client import NoExtractableText
from app.dataservices.bifrost_model_service import BifrostModelResolutionError, BifrostCredentialError
from app.core.parsers import UnsupportedFileFormatError, UnsupportedParserError
from app.services.activity_progress_service import ActivityProgress
from app.services.bulk_index_job_service import BulkIndexJobService
from app.services.embedding_service import EmbeddingService
from shared.embedding_space import embedding_space
from app.services.embedding_preparation import resolve_preparation, prepare_chunks
from app.services.embedding_overflow import embed_with_overflow_recovery
from app.services.file_identity_service import FileIdentityService
from app.services.index_version_service import legacy_publication_profile
from app.services.persistence_service import PersistenceService
from app.services.native_storage_service import NativeStorageError
from app.services.pipeline_steps import (
    _normalize_file_change, _resolve_file_type, _resolve_embedding_profile,
    _iter_parsed_chunks, _embed_local_batch, EmbeddingCapacityBusy, LOCAL_EMBED_TIMEOUT_SECONDS,
)


class TaskCancelled(Exception):
    pass


class DeliveryLost(Exception):
    pass


class IndexTargetChanged(Exception):
    """Retry this unacknowledged delivery against the current corpus and embedding configuration."""


def index_target(session):
    """Return the active index UUID and default embedding profile revision for optimistic write checks."""
    return session.execute("SELECT (SELECT id FROM indexing.index_versions WHERE role='active'), "
                           "(SELECT ROW(id,xmin)::text FROM ai.embedding_profiles "
                           "WHERE is_default AND is_active LIMIT 1 FOR SHARE)").fetchone()


def run_embedding_settings(session, event, target):
    """Return a bulk run's persisted profile and legacy publication metadata.

    Only the initializing delivery contacts the provider. Its transaction holds
    a run-specific lock, independent of corpus writes. Failure rolls back the
    snapshot and releases the lock for another attempt.
    """
    key = (event['bulk_job_id'], event['bulk_run_number'])
    read = 'SELECT snapshot FROM indexing.run_embedding_settings WHERE job_id=%s AND run_number=%s'
    row = session.execute(read, key).fetchone()
    if not row:
        with session.transaction():
            session.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                            (f'run-embedding-settings:{key[0]}:{key[1]}',))
            row = session.execute(read, key).fetchone()
            if not row:
                profile = resolve_preparation(_resolve_embedding_profile())
                snapshot = dict(profile=profile, legacy=legacy_publication_profile(session, profile),
                                index_id=str(target[0]) if target[0] else None, revision=target[1])
                if index_target(session) != target:
                    raise IndexTargetChanged('Index configuration changed while resolving run settings.')
                session.execute('INSERT INTO indexing.run_embedding_settings(job_id,run_number,snapshot) VALUES (%s,%s,%s)',
                                (*key, Jsonb(snapshot)))
                return profile, snapshot['legacy']
    snapshot = row[0]
    if snapshot['revision'] != target[1] or (snapshot['index_id'] and snapshot['index_id'] != str(target[0])):
        raise ValueError('The embedding configuration changed after this run started. Start a new sync.')
    return snapshot['profile'], snapshot['legacy']


logger = logging.getLogger(__name__)


def embedding_batches(chunks, batch_size: int, vector_dimensions: int, byte_budget: int, *, clean=True):
    """Yield cleaned chunks in configured batches bounded by estimated resident memory."""
    batch, batch_bytes = [], 0
    try:
        for text in chunks:
            if clean:
                text = text.replace('\x00', ' ').strip()
            if not text:
                continue
            estimated_bytes = len(text.encode()) + vector_dimensions * 40
            if estimated_bytes > byte_budget:
                raise ValueError('Chunk and embedding exceed PIPELINE_BUFFER_BYTES')
            if batch and (len(batch) >= batch_size or batch_bytes + estimated_bytes > byte_budget):
                yield batch
                batch, batch_bytes = [], 0
            batch.append(text)
            batch_bytes += estimated_bytes
            if len(batch) == batch_size:
                # Do not read ahead from the parser once a request is full.
                yield batch
                batch, batch_bytes = [], 0
    except Exception:
        if batch:
            yield batch
        raise
    if batch:
        yield batch


class RetryExhausted(Exception):
    pass


class RetryBudget:
    """One failure budget shared by all stages and attempts of a delivery."""
    def __init__(self, file_path):
        self.file_path = file_path
        self.failures = 0
        self.resume_epoch = None

    def failed(self, error):
        self.failures += 1
        if self.failures >= 5:
            message = f'File retry limit exceeded after 5 failures: {type(error).__name__}: {error}'
            logger.error('%s; file=%s', message, self.file_path, exc_info=True)
            raise RetryExhausted(message) from error

    def backoff_seconds(self):
        if not self.failures:
            return 0  # A paused batch waits for Resume instead.
        if self.failures >= 3:
            return 600 if self.failures == 3 else 3600
        upper = 60 * (2 ** (self.failures - 1))
        return random.uniform(upper / 2, upper)


def transient(error):
    if isinstance(error, RetryExhausted):
        return False
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, NativeStorageError):
            return error.status in {408, 425, 429} or error.status >= 500
        if isinstance(error, HTTPError):
            return error.code in {408, 425, 429} or error.code >= 500
        if isinstance(error, (URLError, ConnectionError, TimeoutError, IncompleteRead, BadStatusLine, gaierror, psycopg.OperationalError, grpc.RpcError)):
            return True
        error = error.__cause__ or error.__context__
    return False


def cloud_rate_limit(error):
    cloud, seen = False, set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        cloud = cloud or isinstance(error, BifrostModelResolutionError)
        if isinstance(error, HTTPError):
            return error if cloud and error.code == 429 else None
        error = error.__cause__ or error.__context__
    return None


def retry_after(error):
    value = (error.headers or {}).get('Retry-After', '')
    try:
        seconds = float(value)
        return max(0, seconds) if seconds < float('inf') else 0
    except (ValueError, TypeError):
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 0


def run_file(event, stop: threading.Event, retry_budget=None):
    """Process one broker event and return its durable file result.

    The event identifies a path, operation and optional bulk job/run. Delivery
    loss interrupts the generation. A paused bulk job retains its delivery
    until an administrator resumes or cancels it.
    """
    retry_budget = retry_budget or RetryBudget(event['file_path'])
    generation = uuid4()
    # A receipt may complete its folder job. Notify Native only after the outer
    # transaction commits and releases the corpus lock.
    completions = []
    jobs = BulkIndexJobService(receipt_completion=completions.append)
    progress = ActivityProgress({'workflow_id': event['message_id'], 'workflow_run_id': str(generation),
        'activity_id': 'file', 'activity_attempt': 1}, event)

    def check():
        """Fence this delivery against broker loss, cancellation and a newer run before writing."""
        if stop.is_set():
            raise DeliveryLost('Broker delivery ended')
        if event.get('bulk_job_id'):
            job = jobs.get(UUID(event['bulk_job_id']))
            while job.status in ('paused', 'backoff') and job.run_number == event['bulk_run_number']:
                progress.report({'stage': 'Paused' if job.status == 'paused' else 'Backing off', 'error': job.error})
                was_paused = job.status == 'paused'
                if stop.wait(1):
                    raise DeliveryLost('Broker delivery ended')
                job = jobs.get(UUID(event['bulk_job_id']))
                if was_paused:
                    retry_budget.failures = 0
            if retry_budget.resume_epoch is not None and retry_budget.resume_epoch != job.retry_epoch:
                retry_budget.failures = 0
            retry_budget.resume_epoch = job.retry_epoch
            if job.run_number != event['bulk_run_number'] or job.status in {'cancelled', 'cancel_requested', 'failed'}:
                raise TaskCancelled('Job cancelled or superseded')

    def retry(operation):
        """Retry one pipeline operation, bounding continuous local slot contention."""
        capacity_deadline = None
        while True:
            check()
            try:
                return operation()
            except FileTooLarge:
                raise
            except Exception as error:
                if isinstance(error, EmbeddingCapacityBusy):
                    now = monotonic()
                    if capacity_deadline is None:
                        capacity_deadline = now + LOCAL_EMBED_TIMEOUT_SECONDS
                    if now >= capacity_deadline:
                        detail = (f'This file waited {LOCAL_EMBED_TIMEOUT_SECONDS} seconds for a FastEmbed slot. '
                                  'Check FastEmbed capacity and service logs before retrying.')
                        if not event.get('bulk_job_id'):
                            raise RuntimeError(detail) from error
                        jobs.pause_provider(UUID(event['bulk_job_id']), event['bulk_run_number'],
                                            detail, retry_budget.resume_epoch)
                        capacity_deadline = None
                        continue
                    progress.report({'stage': 'Waiting for embedding capacity'})
                    if stop.wait(random.uniform(.1, .5)):
                        raise DeliveryLost('Broker delivery ended')
                    continue
                capacity_deadline = None
                if isinstance(error, BifrostCredentialError) and event.get('bulk_job_id'):
                    jobs.pause_provider(UUID(event['bulk_job_id']), event['bulk_run_number'],
                        'Native provider credential unavailable. Batch paused; restore Native connectivity '
                        'or update the provider key, then Resume. ' + str(error), retry_budget.resume_epoch)
                    check()
                    retry_budget.failures = 0
                    continue
                if not transient(error):
                    raise
                rate_limit = cloud_rate_limit(error)
                try:
                    retry_budget.failed(error)
                except RetryExhausted:
                    if rate_limit is None or not event.get('bulk_job_id'):
                        raise
                    jobs.pause_provider(UUID(event['bulk_job_id']), event['bulk_run_number'],
                        'Cloud provider rate limit (429). Batch paused after repeated failures. Resume to retry. ' + str(error), retry_budget.resume_epoch)
                    check()
                    retry_budget.failures = 0
                    continue
                progress.report({'stage': 'Waiting for service', 'error': str(error)[:500]})
                wait = max(retry_budget.backoff_seconds(), retry_after(rate_limit) if rate_limit else 0)
                if event.get('bulk_job_id'):
                    jobs.backoff(UUID(event['bulk_job_id']), event['bulk_run_number'], retry_budget.resume_epoch, wait)
                    check()
                    continue
                while wait > 0:
                    interval = min(wait, 1)
                    if stop.wait(interval):
                        raise DeliveryLost('Broker delivery ended')
                    check()
                    wait -= interval

    # A session lock fences attempts after broker connection loss. ALL index and
    # receipt writes use this same DB session: losing it also loses write authority.
    # This is not a pending-work table or scheduler; RabbitMQ assigns every task.
    with psycopg.connect(settings.database_url, autocommit=True) as session:
        jobs.connection = session
        from app.services.embedding_rebuild_service import EmbeddingRebuildService, INDEXING_GATE
        rebuild = EmbeddingRebuildService()
        while True:
            try:
                check()
            except TaskCancelled as error:
                # No file work has started: acknowledge without waiting for a
                # file lock, recording a receipt, or creating a progress row.
                return {'status': 'cancelled', 'error': str(error),
                        'file_path': event['file_path'], 'operation': event['operation']}
            if event.get('bulk_job_id') and event['operation'] != 'delete' and rebuild.active(session):
                # Keep the original delivery and scan accounting until the full
                # file pipeline actually runs. Deferring it as a skipped receipt
                # completes the folder job prematurely and loses its controls.
                progress.report({'stage': 'Waiting for embedding model switch'})
                if stop.wait(1):
                    raise DeliveryLost('Broker delivery ended')
                continue
            if session.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0))',
                               (event['file_path'],)).fetchone()[0]:
                break
            if stop.wait(1):
                raise DeliveryLost('Broker delivery ended')
        persistence = PersistenceService(connection=session)
        previous = jobs.get_message_result(event)
        if previous is not None:
            return previous

        def document_id():
            """Return the path's current document identity, or None if discovery has not registered it."""
            return session.execute("SELECT id FROM indexing.documents WHERE file_path=%s", (event['file_path'],)).fetchone()

        original_target = index_target(session)
        original_document = document_id()

        @contextmanager
        def corpus_write(*, allow_rebuild=False):
            """Fence a short database write against activation without locking parsing or provider calls."""
            completions.clear()
            with session.transaction():
                session.execute('SELECT pg_advisory_xact_lock_shared(%s)', (INDEXING_GATE,))
                if index_target(session) != original_target or (not allow_rebuild and rebuild.active(session)):
                    raise IndexTargetChanged('Index configuration changed; retry the delivery.')
                yield
            for completion in completions:
                jobs.record_completion(completion)

        if event['operation'] == 'delete' and rebuild.active(session):
            normalized_delete = retry(lambda: _normalize_file_change(event))
            if normalized_delete['operation'] == 'delete':
                result = {'status': 'deleted'}
                with corpus_write(allow_rebuild=True):
                    persistence.delete_document(event['file_path'])
                    jobs.record_message_result(event, result)
                progress.report({'stage': 'Deleted'})
                return result
            event = normalized_delete
        with corpus_write(allow_rebuild=True):
            deferred = rebuild.defer(session, event)
            if deferred:
                if event.get('bulk_job_id'):
                    raise IndexTargetChanged('Wait for the replacement before processing this folder delivery.')
                result = {'status': 'skipped', 'reason': 'embedding_rebuild',
                          'file_path': event['file_path'], 'operation': event['operation']}
                jobs.record_message_result(event, result)
        if deferred:
            progress.report({'stage': 'Indexing deferred until embedding model switch'})
            return result
        request = None
        normalized = event
        count = 0

        def interrupt_generation(reason=None):
            """Mark only this attempt's still-current generation partial before retry or cancellation."""
            if request:
                with corpus_write():
                    partial = persistence.finish_generation({**request, 'chunk_count': count, 'error': reason},
                                                           interrupted=True)
                    if partial['status'] == 'skipped':
                        raise IndexTargetChanged('File generation was removed during the attempt.')
                    persistence.record_retry_failure(normalized)

        try:
            check()
            normalized = retry(lambda: _normalize_file_change(event))
            if normalized['operation'] != 'delete':
                limit = read_limit_mb(session) * BYTES_PER_MB
                check_size(normalized['source_size_bytes'], limit)
            if normalized['operation'] == 'delete':
                check()
                with corpus_write(allow_rebuild=True):
                    persistence.delete_document(event['file_path'])
                result = {'status': 'deleted'}
            elif normalized['file_path'].lower().endswith(tuple(AUDIO_EXTENSIONS)) and not retry(audio_enabled):
                result = {'status': 'skipped', 'reason': 'audio_disabled'}
            else:
                file_type = retry(lambda: _resolve_file_type(normalized))
                if not file_type['supported']:
                    raise UnsupportedFileFormatError('No configured parser supports this file type')
                if event.get('bulk_job_id'):
                    profile, legacy_profile = retry(lambda: run_embedding_settings(session, event, original_target))
                else:
                    profile = retry(lambda: resolve_preparation(_resolve_embedding_profile()))
                if retry(lambda: persistence.preparation_stale(normalized['file_path'],
                        profile['generation_preparation_id'])):
                    normalized = {**normalized, 'force_reindex': True}
                identity = retry(lambda: FileIdentityService(persistence=persistence, max_bytes=limit,
                    heartbeat=lambda _: check()).evaluate(normalized))
                if identity['status'] == 'unchanged':
                    result = {'status': 'unchanged'}
                elif identity['status'] == 'deferred':
                    result = {'status':'skipped','reason':'retry_policy'}
                else:
                    normalized = identity['event']
                    if not event.get('bulk_job_id'):
                        legacy_profile = retry(lambda: legacy_publication_profile(session, profile))
                    check()
                    # Retain the attempted fingerprint even if the worker exits abruptly.
                    with corpus_write():
                        if original_document != document_id():
                            raise IndexTargetChanged('File was removed or replaced before parsing.')
                        if original_target[0] is None:
                            # Pin the first real target before inference so concurrent first
                            # files share its identity just as they do on an established index.
                            session.execute("INSERT INTO indexing.index_versions(role,profile,activated_at) "
                                            "VALUES ('active',%s,now()) ON CONFLICT (role) DO NOTHING",
                                            (Jsonb(profile),))
                            original_target = index_target(session)
                            if event.get('bulk_job_id'):
                                # First publication on an empty installation establishes
                                # the target for later deliveries using this snapshot.
                                session.execute("UPDATE indexing.run_embedding_settings SET snapshot="
                                                "jsonb_set(snapshot,'{index_id}',to_jsonb(%s::text)) "
                                                "WHERE job_id=%s AND run_number=%s AND snapshot->>'index_id' IS NULL",
                                                (str(original_target[0]),event['bulk_job_id'],event['bulk_run_number']))
                        persistence.record_retry_failure(normalized)
                        persistence.begin_embedding_generation(normalized['file_path'], generation,
                            normalized.get('source_modified_ns'), normalized.get('folder_id'))
                    request = {'event': normalized, 'max_bytes': limit, 'generation_id': str(generation),
                               'preparation_id': profile['generation_preparation_id'], 'profile': profile,
                               'legacy_profile': legacy_profile, 'parser_candidates': file_type['parser_candidates'],
                               'stop': stop, 'check': check}
                    with closing(_iter_parsed_chunks(request, progress.report)) as chunks:
                        budget = int(os.environ.get('PIPELINE_BUFFER_BYTES', str(4 * 1024 * 1024)))
                        prepared_chunks = prepare_chunks(chunks, profile, check, retry)
                        batch_size = profile.get('embedding_batch_size', default_embedding_batch_size(profile['route_type']))
                        if profile['route_type'] == 'cloud_bifrost':
                            batch_size = min(batch_size, 300000 // profile['preparation']['max_tokens'])
                        for texts in embedding_batches(prepared_chunks, batch_size,
                                                       profile['vector_dimensions'], budget, clean=False):
                            check()
                            progress.report({'stage': 'Embedding', 'completed_chunks': count})
                            def embed_parts(parts):
                                if profile['route_type'] == 'local_fastembed':
                                    return retry(lambda: _embed_local_batch(parts, profile['model_reference'],
                                        profile['vector_dimensions'], {'embedding_request_id': f'{generation}:{count}',
                                        'message_id': event['message_id'],
                                        'generation_id': str(generation), 'chunk_index': count,
                                        'chunk_count': len(parts),
                                        'file_path': event['file_path']}, preparation_id=profile['preparation']['preparation_id']))
                                return retry(lambda: EmbeddingService().embed_cloud_batch(parts,
                                    profile['model_reference'], profile['vector_dimensions'],
                                    sync_run={'job_id': event['bulk_job_id'], 'run_number': event['bulk_run_number']}
                                    if event.get('bulk_job_id') else None, chunk_chars=profile.get('chunk_chars'), chunk_target_tokens=profile.get('chunk_target_tokens', 400)))
                            vectors = embed_with_overflow_recovery(texts, embed_parts, check=check)
                            check()
                            progress.report({'stage': 'Saving', 'completed_chunks': count})
                            with corpus_write():
                                for offset, (text, vector) in enumerate(vectors):
                                    if persistence.persist_generation_chunk(normalized['file_path'], generation, count + offset,
                                            text, vector, embedding_space=embedding_space(profile)) is None:
                                        raise IndexTargetChanged('File generation was removed or replaced.')
                            count += len(vectors)
                    check()
                    with corpus_write():
                        result = persistence.finish_generation({**request, 'chunk_count': count})
                        if result['status'] == 'skipped':
                            raise IndexTargetChanged('File generation was removed before publication.')
                        if result['status'] == 'indexed':
                            persistence.clear_retry_failure(event['file_path'])
                            result.update(file_path=event['file_path'], operation=event['operation'])
                            jobs.record_message_result(event, result)
                    if result['status'] == 'indexed':
                        progress.report({'stage': 'Completed', 'completed_chunks': count})
                        return result
        except IndexTargetChanged:
            raise
        except FileTooLarge as error:
            check()
            result = {'status': 'skipped', 'reason': 'file_too_large', 'detail': str(error),
                      'size_bytes': error.size, 'limit_bytes': error.limit,
                      'file_path': event['file_path'], 'operation': event['operation']}
            # Commit removal, retry-state cleanup and the skip receipt together under the path lock.
            with corpus_write():
                persistence.delete_document(event['file_path'])
                persistence.clear_retry_failure(event['file_path'])
                jobs.record_message_result(event, result)
            progress.report({'stage': 'Skipped', 'detail': str(error), 'completed_chunks': 0})
            return result
        except NoExtractableText:
            check()
            with corpus_write():
                finished = persistence.finish_generation({**request, 'chunk_count': 0})
                if finished['status'] == 'skipped':
                    raise IndexTargetChanged('File generation was removed before publication.')
            result = {'status': 'skipped', 'reason': 'no_text'}
        except DeliveryLost:
            interrupt_generation()
            raise
        except Exception as error:
            if transient(error):
                try:
                    retry_budget.failed(error)
                except RetryExhausted as exhausted:
                    error = exhausted
            if isinstance(error, RetryExhausted) and event.get('bulk_job_id'):
                # Keep this delivery unfinished. The consumer retries the same
                # file, and check() waits for Resume before any further work.
                jobs.pause_provider(UUID(event['bulk_job_id']), event['bulk_run_number'],
                    'Batch paused after repeated transient failures. Resume to retry the pending file. ' + str(error), retry_budget.resume_epoch)
                interrupt_generation()
                retry_budget.failures = 0
                raise error.__cause__ or error
            if transient(error):
                interrupt_generation()
                if event.get('bulk_job_id'):
                    jobs.backoff(UUID(event['bulk_job_id']), event['bulk_run_number'], retry_budget.resume_epoch,
                                 retry_budget.backoff_seconds())
                raise  # Consumer retries this same task, never advances its queue.
            result = {'status': 'cancelled' if isinstance(error, TaskCancelled) else
                      'unsupported' if isinstance(error, (UnsupportedFileFormatError, UnsupportedParserError)) else 'failed',
                      'error': str(error)[:4000]}
            interrupt_generation(str(error))
        with corpus_write(allow_rebuild=result['status'] in {'deleted', 'cancelled'}):
            if result['status'] == 'failed' and not request:
                persistence.record_retry_failure(normalized)
            if result['status'] in {'indexed','deleted','unchanged'} or result.get('reason') == 'no_text':
                persistence.clear_retry_failure(event['file_path'])
            result = {**result, 'file_path': event['file_path'], 'operation': event['operation']}
            jobs.record_message_result(event, result)
        progress.report({'stage': 'Completed' if result['status'] == 'indexed' else
            'Retry deferred' if result.get('reason') == 'retry_policy' else
            'No text' if result.get('reason') == 'no_text' else
            'Cancelled' if result['status'] == 'cancelled' else 'Partial' if count else
            'Failed' if result['status'] == 'failed' else 'Unsupported' if result['status'] == 'unsupported' else 'Skipped',
            'completed_chunks': count})
        return result
