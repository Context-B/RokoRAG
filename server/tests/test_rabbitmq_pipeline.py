# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Runner regressions plus opt-in tests against isolated PostgreSQL/RabbitMQ."""
import pytest
import asyncio
from dataclasses import replace
from contextlib import ExitStack
import json
import os
import runpy
from pathlib import Path
import threading
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from multiprocessing import get_context
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from urllib.error import HTTPError

import aio_pika
import psycopg
from psycopg.conninfo import conninfo_to_dict

from app.services import file_runner as runner
from shared.rabbitmq import Publisher, canonical_file_path, file_queue


def _read_settings_after_restart(url, job):
    """Open a fresh worker process and DB session. Any provider lookup here would repeat initialization."""
    event = dict(bulk_job_id=str(job), bulk_run_number=1)
    with psycopg.connect(url, autocommit=True) as conn, patch.object(
            runner, '_resolve_embedding_profile', side_effect=AssertionError('Repeated settings lookup')):
        profile, _ = runner.run_embedding_settings(conn, event, runner.index_target(conn))
        return profile['generation_preparation_id']


class RoutingTests(unittest.TestCase):
    def test_retry_after_accepts_seconds_dates_and_invalid_headers(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.retry_after() runs.
        THEN retry after accepts seconds dates and invalid headers.
        """
        from datetime import datetime, timezone, timedelta
        from email.utils import format_datetime
        for value, expected in [('120', 120), ('invalid', 0), ('-1', 0)]:
            error = HTTPError('http://test', 429, '', {'Retry-After': value}, None)
            self.assertEqual(runner.retry_after(error), expected)
        date = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=60))
        seconds = runner.retry_after(HTTPError('http://test', 429, '', {'Retry-After': date}, None))
        self.assertTrue(58 <= seconds <= 60)

    def test_canonical_windows_paths_and_posix_case(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN canonical_file_path() runs.
        THEN canonical_file_path() equals 'c:/data/file.txt' and file_queue() equals
          file_queue().
        """
        self.assertEqual(canonical_file_path(r'C:\DATA\a\..\FILE.txt'), 'c:/data/file.txt')
        self.assertEqual(file_queue(r'C:\DATA\FILE.txt'), file_queue('c:/data/file.txt'))
        self.assertNotEqual(canonical_file_path('/data/A.txt'), canonical_file_path('/data/a.txt'))

    def test_retryable_service_errors_and_permanent_input_errors(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.transient() runs.
        THEN runner.transient() is true and runner.transient() is false.
        """
        for code in (429, 500, 503, 504):
            self.assertTrue(runner.transient(HTTPError('http://test', code, '', {}, None)))
        self.assertFalse(runner.transient(HTTPError('http://test', 422, '', {}, None)))
        self.assertFalse(runner.transient(ValueError('bad input')))
        self.assertTrue(runner.transient(runner.NativeStorageError('agent offline')))
        self.assertFalse(runner.transient(runner.NativeStorageError('forbidden', 403)))


class CancelledQueueDrainTests(unittest.TestCase):
    def test_cancelled_or_superseded_tasks_do_not_wait_for_file_lock(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN self.check_drain() runs.
        THEN the assertions verify cancelled or superseded tasks do not wait for file
          lock.
        """
        for status, run in (('cancelled', 1), ('cancel_requested', 1), ('failed', 1), ('running', 2)):
            with self.subTest(status=status, run=run):
                self.check_drain([Mock(status=status, run_number=run)], expected_locks=0)

    def test_cancellation_while_waiting_for_lock_stops_before_next_lock_attempt(self):
        """
        GIVEN the RabbitMQ pipeline scenario where waiting for lock stops before next
          lock attempt.
        WHEN self.check_drain() runs.
        THEN cancellation while waiting for lock stops before next lock attempt.
        """
        self.check_drain([Mock(status='running', run_number=1),
                          Mock(status='cancelled', run_number=1)], expected_locks=1)

    def test_backoff_remains_cancellable_and_checks_supersession(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN self.check_drain() runs.
        THEN backoff remains cancellable and checks supersession.
        """
        for status, run in [('cancel_requested', 1), ('running', 2)]:
            self.check_drain([Mock(status='backoff', run_number=1, error=None),
                              Mock(status=status, run_number=run)], expected_locks=0, expected_reports=1)

    def check_drain(self, states, expected_locks, expected_reports=0):
        event = {'message_id': str(uuid4()), 'bulk_job_id': str(uuid4()),
                 'bulk_run_number': 1, 'file_path': '/test/busy.pdf', 'operation': 'update'}
        stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        with patch.object(runner.psycopg, 'connect') as connect, \
             patch.object(runner, 'BulkIndexJobService') as service, \
             patch.object(runner, 'PersistenceService') as persistence, \
             patch.object(runner, 'ActivityProgress') as progress, \
             patch.object(runner, '_normalize_file_change') as normalize:
            session = connect.return_value.__enter__.return_value
            session.execute.return_value.fetchone.return_value = (False,)
            jobs = service.return_value
            jobs.get.side_effect = states
            result = runner.run_file(event, stop)
            self.assertEqual(result['status'], 'cancelled')
            file_locks = [call for call in session.execute.call_args_list
                          if 'pg_try_advisory_lock' in call.args[0]]
            self.assertEqual(len(file_locks), expected_locks)
            jobs.record_message_result.assert_not_called()
            persistence.assert_not_called()
            normalize.assert_not_called()
            self.assertEqual(progress.return_value.report.call_count, expected_reports)


class FileRetryWaitTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_backoff_is_left_to_runner_without_extra_delay(self):
        """
        GIVEN the RabbitMQ pipeline case configured with shutdown.
        WHEN worker.wait_for_file_retry() runs.
        THEN batch backoff is left to runner without extra delay.
        """
        from unittest.mock import AsyncMock
        from app.workers import pipeline_worker as worker
        shutdown = Mock(is_set=Mock(return_value=False), wait=AsyncMock())
        await worker.wait_for_file_retry({'bulk_job_id': str(uuid4())}, threading.Event(), shutdown, 3600)
        shutdown.wait.assert_not_awaited()

    async def test_shutdown_or_delivery_loss_skips_wait(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN worker.wait_for_file_retry() runs.
        THEN shutdown or delivery loss skips wait.
        """
        from unittest.mock import AsyncMock
        from app.workers import pipeline_worker as worker
        for shutdown_set, stop_set in [(True, False), (False, True)]:
            shutdown = Mock(is_set=Mock(return_value=shutdown_set), wait=AsyncMock())
            stop = Mock(is_set=Mock(return_value=stop_set))
            await worker.wait_for_file_retry({}, stop, shutdown, 3600)
            shutdown.wait.assert_not_awaited()


class RetryLimitTests(unittest.TestCase):
    def setUp(self):
        """Provide the persisted size setting while retry tests isolate the database."""
        self.enterContext(patch.object(runner, 'legacy_publication_profile', return_value=(None, None)))
        self.enterContext(patch.object(runner, 'run_embedding_settings', side_effect=lambda *args:
            (runner.resolve_preparation(runner._resolve_embedding_profile()), (None, None))))
        self.enterContext(patch.object(runner, 'read_limit_mb', return_value=100))
        rebuild = patch('app.services.embedding_rebuild_service.EmbeddingRebuildService')
        rebuild_mock = rebuild.start()
        rebuild_mock.return_value.active.return_value = False
        rebuild_mock.return_value.defer.return_value = False
        self.addCleanup(rebuild.stop)
        resolver = patch.object(runner, 'resolve_preparation', side_effect=lambda profile: {
            **profile, 'preparation': {'preparation_id':'test', 'model':'text-embedding-3-small', 'max_tokens':8192},
            'generation_preparation_id':'test'})
        resolver.start()
        self.addCleanup(resolver.stop)
        local = patch('app.services.embedding_preparation.local_request', side_effect=lambda path, body: {
            'preparation_id': 'test', 'chunks': [{'text':text} for text in body['texts']]})
        local.start()
        self.addCleanup(local.stop)

    def test_full_index_waits_for_model_switch_without_losing_job_or_source_parse(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN str() runs.
        THEN full index waits for model switch without losing job or source parse.
        """
        from app.services.embedding_rebuild_service import EmbeddingRebuildService
        from types import SimpleNamespace
        for outcome in ('activated', 'cancelled', 'superseded', 'disconnected'):
            with self.subTest(outcome=outcome), ExitStack() as stack:
                rebuild = EmbeddingRebuildService.return_value
                rebuild.reset_mock()
                rebuild.active.side_effect = lambda _: not stop.wait.called
                event = {'message_id': str(uuid4()), 'bulk_job_id': str(uuid4()), 'bulk_scan_id': str(uuid4()),
                         'bulk_run_number': 1, 'force_reindex': True, 'folder_id': str(uuid4()),
                         'file_path': '/new-folder/new-file.txt', 'operation': 'update'}
                job = SimpleNamespace(status='running', run_number=1, retry_epoch=0)
                session = stack.enter_context(patch.object(runner.psycopg, 'connect')).return_value.__enter__.return_value
                session.execute.return_value.fetchone.return_value = (True,)
                jobs = stack.enter_context(patch.object(runner, 'BulkIndexJobService')).return_value
                jobs.get.return_value = job
                jobs.get_message_result.return_value = None
                progress = stack.enter_context(patch.object(runner, 'ActivityProgress')).return_value
                persistence = stack.enter_context(patch.object(runner, 'PersistenceService')).return_value
                persistence.preparation_stale.return_value = False
                persistence.finish_generation.return_value = {'status': 'indexed'}
                stack.enter_context(patch.object(runner, '_normalize_file_change', return_value={**event, 'source_size_bytes': 1}))
                stack.enter_context(patch.object(runner, '_resolve_file_type', return_value={'supported': True, 'parser_candidates': []}))
                identity = stack.enter_context(patch.object(runner, 'FileIdentityService')).return_value
                identity.evaluate.return_value = {'status': 'changed', 'event': event}
                stack.enter_context(patch.object(runner, '_resolve_embedding_profile', return_value={
                    'route_type': 'cloud_bifrost', 'model_reference': 'new-model', 'vector_dimensions': 3, 'embedding_batch_size': 1}))
                parse = stack.enter_context(patch.object(runner, '_iter_parsed_chunks', side_effect=lambda *args: (t for t in ['new source text'])))
                embed = stack.enter_context(patch.object(runner, 'EmbeddingService')).return_value.embed_cloud_batch
                embed.return_value = [[.1, .2, .3]]
                stop = Mock(is_set=Mock(return_value=False))
                def wait(seconds):
                    # The replacement worker must be able to acquire the exclusive
                    # gate, and this file must still be unfinished in its scan.
                    self.assertFalse(any('pg_try_advisory_lock' in c.args[0] for c in session.execute.call_args_list))
                    parse.assert_not_called()
                    jobs.record_message_result.assert_not_called()
                    rebuild.defer.assert_not_called()
                    if outcome == 'cancelled': job.status = 'cancel_requested'
                    if outcome == 'superseded': job.run_number = 2
                    return outcome == 'disconnected'
                stop.wait.side_effect = wait
                if outcome == 'disconnected':
                    with self.assertRaises(runner.DeliveryLost): runner.run_file(event, stop)
                    jobs.record_message_result.assert_not_called()
                    parse.assert_not_called()
                else:
                    result = runner.run_file(event, stop)
                    if outcome == 'activated':
                        self.assertEqual(result['status'], 'indexed')
                        parse.assert_called_once()
                        self.assertTrue(parse.call_args.args[0]['event']['force_reindex'])
                        self.assertEqual(parse.call_args.args[0]['profile']['model_reference'], 'new-model')
                        self.assertEqual(embed.call_args.kwargs['sync_run'], {'job_id': event['bulk_job_id'], 'run_number': 1})
                        jobs.record_message_result.assert_called_once_with(event, result)
                    else:
                        self.assertEqual(result['status'], 'cancelled')
                        parse.assert_not_called()
                        jobs.record_message_result.assert_not_called()
                progress.report.assert_any_call({'stage': 'Waiting for embedding model switch'})
                stop.wait.assert_called_once_with(1)

    def test_embedding_batches_respect_count_clean_text_and_memory_limit(self):
        """
        GIVEN the RabbitMQ pipeline case configured with chunks.
        WHEN runner.embedding_batches() runs.
        THEN list() equals [['first', 'second'], ['third']] and list() equals
          [['12345'], ['67890']].
        """
        chunks = ['', ' first\x00 ', 'second', 'third']
        self.assertEqual(list(runner.embedding_batches(chunks, 2, 1, 1000)),
                         [['first', 'second'], ['third']])
        self.assertEqual(list(runner.embedding_batches(['12345', '67890'], 64, 1, 46)),
                         [['12345'], ['67890']])

    def test_embedding_batches_flush_parsed_chunks_before_rethrowing_parser_failure(self):
        """
        GIVEN the RabbitMQ pipeline case configured with batches.
        WHEN next() runs.
        THEN next() equals ['useful'].
        """
        def chunks():
            yield 'useful'
            raise ValueError('partial parser result')
        batches = runner.embedding_batches(chunks(), 64, 1, 1000)
        self.assertEqual(next(batches), ['useful'])
        with self.assertRaisesRegex(ValueError, 'partial parser result'):
            next(batches)

    def test_file_backoff_grows_with_shared_failure_budget(self):
        """
        GIVEN RabbitMQ pipeline with shared failure budget.
        WHEN budget.backoff_seconds() runs.
        THEN budget.backoff_seconds() equals 0 and budget.backoff_seconds() equals 60.
        """
        budget = runner.RetryBudget('/test/file.pdf')
        with patch.object(runner.random, 'uniform', side_effect=lambda low, high: high) as jitter:
            self.assertEqual(budget.backoff_seconds(), 0)
            budget.failed(TimeoutError())
            self.assertEqual(budget.backoff_seconds(), 60)
            jitter.assert_called_with(30, 60)
            budget.failed(TimeoutError())
            self.assertEqual(budget.backoff_seconds(), 120)
            jitter.assert_called_with(60, 120)
            budget.failed(TimeoutError())
            self.assertEqual(budget.backoff_seconds(), 600)
            budget.failed(TimeoutError())
            self.assertEqual(budget.backoff_seconds(), 3600)

    def test_cloud_429_backs_off_then_recovers_or_exhausts_budget(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN event.update() runs.
        THEN embed.call_count equals 1 if recovers == 'credential' else 5 and
          jobs.record_message_result receives no calls.
        """
        for recovers in (True, False, 'resume', 'credential', 'retry_after', 'manual_backoff', 'automatic_backoff'):
            with self.subTest(recovers=recovers), ExitStack() as stack:
                event = {'message_id': str(uuid4()), 'file_path': '/test/file.pdf', 'operation': 'update'}
                stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
                stack.enter_context(patch.object(runner.psycopg, 'connect'))
                jobs = stack.enter_context(patch.object(runner, 'BulkIndexJobService')).return_value
                jobs.get_message_result.return_value = None
                if recovers in ('resume', 'credential', 'manual_backoff', 'automatic_backoff'):
                    event.update(bulk_job_id=str(uuid4()), bulk_run_number=1)
                    job = Mock(status='running', run_number=1, retry_epoch=0, error='Rate limit')
                    jobs.get.return_value = job
                    jobs.pause_provider.side_effect = lambda *args: setattr(job, 'status', 'paused')
                    if recovers in ('manual_backoff', 'automatic_backoff'):
                        jobs.backoff.side_effect = lambda *args: setattr(job, 'status', 'backoff')
                    def resume_on_wait(seconds):
                        if job.status == 'paused':
                            self.assertEqual(embed.call_count, 1 if recovers == 'credential' else 5)
                            jobs.record_message_result.assert_not_called()
                            job.status = 'running'
                        if job.status == 'backoff':
                            if recovers == 'manual_backoff':
                                job.retry_epoch += 1
                            job.status = 'running'
                        return False
                    stop.wait.side_effect = resume_on_wait
                stack.enter_context(patch.object(runner, 'ActivityProgress'))
                persistence = stack.enter_context(patch.object(runner, 'PersistenceService')).return_value
                persistence.finish_generation.return_value = {'status': 'indexed'}
                stack.enter_context(patch.object(runner, '_normalize_file_change', return_value={**event, 'source_size_bytes': 1}))
                stack.enter_context(patch.object(runner, '_resolve_file_type', return_value={'supported': True, 'parser_candidates': []}))
                identity = stack.enter_context(patch.object(runner, 'FileIdentityService')).return_value
                identity.evaluate.return_value = {'status': 'changed', 'event': event}
                stack.enter_context(patch.object(runner, '_resolve_embedding_profile', return_value={
                    'route_type': 'cloud_bifrost', 'model_reference': 'test-model',
                    'vector_dimensions': 3, 'embedding_batch_size': 1}))
                stack.enter_context(patch.object(runner, '_iter_parsed_chunks', return_value=(text for text in ['', ' \t\n', '\x00\t\n', ' \tsame\x00chunk\n\x00'])))
                stack.enter_context(patch.object(runner, 'embedding_space', return_value='test-space'))
                embed = stack.enter_context(patch.object(runner, 'EmbeddingService')).return_value.embed_cloud_batch
                error = runner.BifrostModelResolutionError('Provider rate limit (429)')
                error.__cause__ = HTTPError('http://test', 429, 'Rate limit',
                    {'Retry-After': '180' if recovers == 'retry_after' else '5'}, None)
                embed.side_effect = [error] * 4 + [[[.1, .2, .3]] if recovers else error]
                if recovers == 'resume':
                    embed.side_effect = [error] * 5 + [[ [.1, .2, .3] ]]
                if recovers == 'credential':
                    embed.side_effect = [runner.BifrostCredentialError('Native lookup exhausted'), [[.1, .2, .3]]]
                stack.enter_context(patch.object(runner.logger, 'error'))
                stack.enter_context(patch.object(runner.random, 'uniform', side_effect=lambda low, high: high))
                result = runner.run_file(event, stop)
                self.assertEqual(embed.call_count, 2 if recovers == 'credential' else 6 if recovers == 'resume' else 5)
                self.assertTrue(all(call.args[0] == ['same chunk'] for call in embed.call_args_list))
                waits = [call.args[0] for call in stop.wait.call_args_list]
                self.assertEqual(sum(waits), 4 if recovers in ('manual_backoff', 'automatic_backoff') else 1 if recovers in ('credential', 'resume')
                                 else 4560 if recovers == 'retry_after' else 4380)
                if recovers in ('manual_backoff', 'automatic_backoff'):
                    jobs.pause_provider.assert_not_called()
                    self.assertEqual([call.args[3] for call in jobs.backoff.call_args_list],
                                     [60, 60, 60, 60] if recovers == 'manual_backoff' else [60, 120, 600, 3600])
                if recovers in ('resume', 'credential'):
                    jobs.pause_provider.assert_called_once()
                    if recovers == 'resume':
                        self.assertEqual([call.args[3] for call in jobs.backoff.call_args_list], [60, 120, 600, 3600])
                    self.assertEqual(embed.call_args.kwargs['sync_run'],
                                     {'job_id': event['bulk_job_id'], 'run_number': 1})
                self.assertEqual(result['status'], 'indexed' if recovers else 'failed')
                if recovers:
                    persistence.persist_generation_chunk.assert_called_once()
                    self.assertEqual(persistence.persist_generation_chunk.call_args.args[2:4], (0, 'same chunk'))
                else:
                    persistence.persist_generation_chunk.assert_not_called()
                    self.assertIn('429', result['error'])
                    self.assertIn('after 5 failures', result['error'])
                jobs.record_message_result.assert_called_once_with(event, result)

    def test_shared_budget_exhaustion_is_permanent_and_logged(self):
        """
        GIVEN the RabbitMQ pipeline case configured with budget.
        WHEN budget.failed() runs.
        THEN shared budget exhaustion is permanent and logged.
        """
        budget = runner.RetryBudget('/test/file.pdf')
        budget.failed(TimeoutError('parser timed out'))
        budget.failed(ConnectionError('embedding unavailable'))
        budget.failed(TimeoutError('parser timed out'))
        budget.failed(TimeoutError('parser timed out'))
        with self.assertLogs(runner.logger, level='ERROR') as logs:
            with self.assertRaises(runner.RetryExhausted) as raised:
                budget.failed(TimeoutError('parser timed out'))
        self.assertFalse(runner.transient(raised.exception))
        self.assertIn('/test/file.pdf', logs.output[0])
        self.assertIn('after 5 failures', str(raised.exception))

    def test_batch_timeout_pauses_and_resume_retries_same_file(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.run_file() runs.
        THEN batch timeout pauses and resume retries same file.
        """
        for stage in ('parser', 'embedding'):
            with self.subTest(stage=stage), ExitStack() as stack:
                event = {'message_id': str(uuid4()), 'file_path': '/test/book.pdf',
                         'operation': 'update', 'bulk_job_id': str(uuid4()), 'bulk_run_number': 1}
                budget = runner.RetryBudget(event['file_path'])
                stop = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
                stack.enter_context(patch.object(runner.psycopg, 'connect'))
                jobs = stack.enter_context(patch.object(runner, 'BulkIndexJobService')).return_value
                jobs.get_message_result.return_value = None
                job = Mock(status='running', run_number=1, error='Timeout')
                jobs.get.return_value = job
                jobs.pause_provider.side_effect = lambda *args: setattr(job, 'status', 'paused')
                stack.enter_context(patch.object(runner, 'ActivityProgress'))
                persistence = stack.enter_context(patch.object(runner, 'PersistenceService')).return_value
                persistence.finish_generation.return_value = {'status': 'indexed'}
                stack.enter_context(patch.object(runner, '_normalize_file_change', return_value={**event, 'source_size_bytes': 1}))
                stack.enter_context(patch.object(runner, '_resolve_file_type', return_value={'supported': True, 'parser_candidates': ['docling']}))
                identity = stack.enter_context(patch.object(runner, 'FileIdentityService')).return_value
                identity.evaluate.return_value = {'status': 'changed', 'event': event}
                stack.enter_context(patch.object(runner, '_resolve_embedding_profile', return_value={
                    'route_type': 'local_fastembed', 'model_reference': 'test',
                    'vector_dimensions': 3, 'embedding_batch_size': 1}))
                stack.enter_context(patch.object(runner, 'embedding_space', return_value='test-space'))
                def timed_out_chunks(*args):
                    yield 'first chunk'
                    raise TimeoutError('parser timed out')
                chunks = stack.enter_context(patch.object(runner, '_iter_parsed_chunks',
                    side_effect=timed_out_chunks if stage == 'parser' else lambda *args: (t for t in ['first chunk'])))
                embed = stack.enter_context(patch.object(runner, '_embed_local_batch', return_value=[[.1, .2, .3]]))
                if stage == 'embedding':
                    embed.side_effect = TimeoutError('embedding timed out')
                with patch.object(runner.logger, 'error'):
                    for _ in range(5 if stage == 'parser' else 1):
                        with self.assertRaises(TimeoutError):
                            runner.run_file(event, stop, budget)
                jobs.pause_provider.assert_called_once()
                jobs.record_message_result.assert_not_called()
                self.assertEqual(job.status, 'paused')
                self.assertTrue(persistence.finish_generation.call_args.kwargs['interrupted'])
                attempts = chunks.call_count
                def resume_on_wait(seconds):
                    self.assertEqual(chunks.call_count, attempts)
                    jobs.record_message_result.assert_not_called()
                    job.status = 'running'
                    return False
                stop.wait.side_effect = resume_on_wait
                chunks.side_effect = lambda *args: (t for t in ['first chunk', 'last chunk'])
                embed.side_effect = None
                result = runner.run_file(event, stop, budget)
                self.assertEqual(result['status'], 'indexed')
                self.assertEqual(budget.failures, 0)
                self.assertEqual(chunks.call_count, attempts + 1)
                jobs.record_message_result.assert_called_once_with(event, result)

    def test_disabled_audio_preserves_the_existing_document(self):
        """GIVEN a matching audio file WHEN transcription is off THEN indexing skips it and keeps its transcript."""
        event = {'message_id': str(uuid4()), 'file_path': '/test/speech.WAV', 'operation': 'update'}
        with ExitStack() as stack:
            stack.enter_context(patch.object(runner.psycopg, 'connect'))
            jobs = stack.enter_context(patch.object(runner, 'BulkIndexJobService')).return_value
            jobs.get_message_result.return_value = None
            stack.enter_context(patch.object(runner, 'ActivityProgress'))
            persistence = stack.enter_context(patch.object(runner, 'PersistenceService')).return_value
            stack.enter_context(patch.object(runner, '_normalize_file_change', return_value={**event, 'source_size_bytes': 1}))
            stack.enter_context(patch.object(runner, 'audio_enabled', return_value=False))
            result = runner.run_file(event, threading.Event())
        self.assertEqual((result['status'], result['reason']), ('skipped', 'audio_disabled'))
        persistence.begin_embedding_generation.assert_not_called()
        persistence.delete_document.assert_not_called()

    def test_exhausted_parser_failure_records_result_without_batch(self):
        """
        GIVEN the RabbitMQ pipeline case configured with event and budget.
        WHEN range() runs.
        THEN exhausted parser failure records result without batch.
        """
        event = {'message_id': str(uuid4()), 'file_path': '/test/file.pdf', 'operation': 'update'}
        budget = runner.RetryBudget(event['file_path'])
        with ExitStack() as stack:
            stack.enter_context(patch.object(runner.psycopg, 'connect'))
            jobs = stack.enter_context(patch.object(runner, 'BulkIndexJobService')).return_value
            jobs.get_message_result.return_value = None
            stack.enter_context(patch.object(runner, 'ActivityProgress'))
            persistence = stack.enter_context(patch.object(runner, 'PersistenceService')).return_value
            stack.enter_context(patch.object(runner, '_normalize_file_change', return_value={**event, 'source_size_bytes': 1}))
            stack.enter_context(patch.object(runner, '_resolve_file_type', return_value={'supported': True, 'parser_candidates': ['docling']}))
            identity = stack.enter_context(patch.object(runner, 'FileIdentityService')).return_value
            identity.evaluate.return_value = {'status': 'changed', 'event': event}
            stack.enter_context(patch.object(runner, '_resolve_embedding_profile', return_value={}))
            stack.enter_context(patch.object(runner, '_iter_parsed_chunks', side_effect=TimeoutError('parser timed out')))
            for _ in range(4):
                with self.assertRaises(TimeoutError):
                    runner.run_file(event, threading.Event(), budget)
            jobs.record_message_result.assert_not_called()
            with self.assertLogs(runner.logger, level='ERROR'):
                result = runner.run_file(event, threading.Event(), budget)
            self.assertEqual(result['status'], 'failed')
            self.assertIn('retry limit exceeded', result['error'])
            jobs.record_message_result.assert_called_once_with(event, result)
            self.assertTrue(persistence.finish_generation.call_args.kwargs['interrupted'])


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get('PIPELINE_TEST_DATABASE_URL'), 'isolated runner PostgreSQL required')
class RunnerPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = os.environ['PIPELINE_TEST_DATABASE_URL']
        if not conninfo_to_dict(cls.url)['dbname'].startswith('rokorag_pipeline_test_'):
            raise RuntimeError('Refusing to reset a non-test database')
        with psycopg.connect(cls.url) as c:
            c.execute('DROP SCHEMA IF EXISTS indexing CASCADE; DROP SCHEMA IF EXISTS crawl CASCADE')
            c.execute('CREATE EXTENSION IF NOT EXISTS vector; CREATE SCHEMA crawl; CREATE TABLE crawl.folders(id uuid PRIMARY KEY)')
            from tests.index_version_fixtures import install_ai_schema
            install_ai_schema(c)
            for migration in sorted(Path('deployment/sql/migrations/indexing').glob('*.sql')):
                c.execute(migration.read_text().split('-- migrate:down')[0])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(runner, 'resolve_preparation', side_effect=lambda p: {
            **p, 'preparation': {'preparation_id':'test'}, 'generation_preparation_id':'test'}))
        self.stack.enter_context(patch('app.services.embedding_preparation.local_request', side_effect=lambda path, body: {
            'preparation_id':'test', 'chunks':[{'text':text} for text in body['texts']]}))
        self.stack.enter_context(patch.object(runner, 'settings', replace(runner.settings, database_url=self.url)))
        self.stack.enter_context(patch.object(runner, 'ActivityProgress'))
        self.stack.enter_context(patch.object(runner, '_normalize_file_change', side_effect=lambda e: {**e, 'source_size_bytes': 1}))
        self.stack.enter_context(patch.object(runner, '_resolve_file_type', return_value={'supported': True, 'parser_candidates': ['text']}))
        identity = self.stack.enter_context(patch.object(runner, 'FileIdentityService'))
        identity.return_value.evaluate.side_effect = lambda e: {'status': 'changed', 'event': e}
        self.stack.enter_context(patch.object(runner, '_resolve_embedding_profile', return_value={
            'route_type': 'local_fastembed', 'model_reference': 'test',
            'vector_dimensions': 3, 'embedding_batch_size': 1}))
        self.embed = self.stack.enter_context(patch.object(runner, '_embed_local_batch', return_value=[[.1, .2, .3]]))
        self.chunks = self.stack.enter_context(patch.object(runner, '_iter_parsed_chunks', side_effect=lambda *a: (text for text in ['first', 'second'])))
        self.event = {'message_id': str(uuid4()), 'file_path': '/test/' + str(uuid4()), 'operation': 'update'}
        self.stop = threading.Event()

    def rows(self):
        with psycopg.connect(self.url) as c:
            return c.execute('SELECT d.status,c.chunk_text FROM indexing.documents d JOIN indexing.document_chunks c ON c.document_id=d.id WHERE d.file_path=%s ORDER BY c.chunk_index', (self.event['file_path'],)).fetchall()

    def test_unchanged_files_share_one_settings_lookup_per_run(self):
        """GIVEN four workers and unchanged files WHEN a worker restarts THEN the run reuses its one resolved profile."""
        job, scan = uuid4(), uuid4()
        with psycopg.connect(self.url) as conn:
            conn.execute("INSERT INTO indexing.bulk_index_jobs(id,scan_id,mode,status,roots,glob_patterns,upsert_count) "
                         "VALUES (%s,%s,'update','running','[]','[]',6)", (job, scan))
        def process(number):
            """Process a distinct delivery with its own database session, as a restarted worker would."""
            event = dict(self.event, file_path=f'/unchanged/{number}', message_id=str(uuid4()),
                         bulk_job_id=str(job), bulk_scan_id=str(scan), bulk_run_number=1)
            return runner.run_file(event, self.stop)['status']

        runner.FileIdentityService.return_value.evaluate.side_effect = lambda e: {'status': 'unchanged'}
        with ThreadPoolExecutor(max_workers=4) as workers:
            self.assertEqual(list(workers.map(process, range(4))), ['unchanged'] * 4)
        with ProcessPoolExecutor(1, mp_context=get_context('spawn')) as restarted:
            self.assertEqual(restarted.submit(_read_settings_after_restart, self.url, job).result(30), 'test')
        self.assertEqual(process(4), 'unchanged')
        self.assertEqual(runner.resolve_preparation.call_count, 1)
        self.embed.assert_not_called()
        self.chunks.assert_not_called()
        self.assertEqual(runner.BulkIndexJobService(self.url).get(job).unchanged, 5)

    def test_failed_settings_lookup_can_retry_and_next_run_resolves_again(self):
        """GIVEN an unavailable provider WHEN initialization retries THEN only successful results persist for that run."""
        job = uuid4()
        event = dict(bulk_job_id=str(job), bulk_run_number=1)
        with psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute("INSERT INTO indexing.bulk_index_jobs(id,mode,status,roots,glob_patterns) "
                         "VALUES (%s,'update','running','[]','[]')", (job,))
            runner.resolve_preparation.side_effect = [TimeoutError('provider busy'), {'model_reference':'A'}, {'model_reference':'B'}]
            target = runner.index_target(conn)
            with self.assertRaises(TimeoutError):
                runner.run_embedding_settings(conn, event, target)
            for _ in range(2):
                profile, _ = runner.run_embedding_settings(conn, event, target)
                self.assertEqual(profile['model_reference'], 'A')
            with self.assertRaisesRegex(ValueError, 'Start a new sync'):
                runner.run_embedding_settings(conn, event, (uuid4(), 'different-revision'))
            event['bulk_run_number'] = 2
            profile, _ = runner.run_embedding_settings(conn, event, target)
            self.assertEqual(profile['model_reference'], 'B')
        self.assertEqual(runner.resolve_preparation.call_count, 3)

    def test_preparation_revision_is_saved_and_stale_files_bypass_unchanged_detection(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.run_file() runs.
        THEN preparation revision is saved and stale files bypass unchanged detection.
        """
        self.assertEqual(runner.run_file(self.event, self.stop)['status'], 'indexed')
        persistence = runner.PersistenceService(self.url)
        self.assertTrue(persistence.preparation_current(self.event['file_path'], 'test'))
        self.assertFalse(persistence.preparation_current(self.event['file_path'], 'different'))
        self.assertTrue(persistence.preparation_stale(self.event['file_path'], 'different'))
        self.assertFalse(persistence.preparation_stale('/not-indexed', 'different'))
        with psycopg.connect(self.url) as connection:
            connection.execute('UPDATE indexing.documents SET preparation_id=NULL WHERE file_path=%s', (self.event['file_path'],))
        changed = {**self.event, 'message_id':str(uuid4())}
        with patch.object(runner, 'FileIdentityService') as identity:
            identity.return_value.evaluate.side_effect = lambda e: {'status':'changed', 'event':e}
            self.assertEqual(runner.run_file(changed, self.stop)['status'], 'indexed')
            self.assertTrue(identity.return_value.evaluate.call_args.args[0]['force_reindex'])
        with psycopg.connect(self.url) as connection:
            connection.execute("UPDATE indexing.documents SET status='partial' WHERE file_path=%s", (self.event['file_path'],))
        self.assertFalse(persistence.preparation_stale(self.event['file_path'], 'different'))

    def test_read_only_preparation_audit_reports_oversized_chunks(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.run_file() runs.
        THEN read only preparation audit reports oversized chunks.
        """
        from app.services import embedding_audit
        self.assertEqual(runner.run_file(self.event, self.stop)['status'], 'indexed')
        folder = uuid4()
        with psycopg.connect(self.url) as connection:
            connection.execute('ALTER TABLE crawl.folders ADD COLUMN IF NOT EXISTS is_active boolean DEFAULT true')
            connection.execute('INSERT INTO crawl.folders(id) VALUES(%s)',(folder,))
            connection.execute('UPDATE indexing.documents SET folder_id=%s WHERE file_path=%s',(folder,self.event['file_path']))
        before = self.rows()
        profile = {'route_type':'local_fastembed','model_reference':'test','vector_dimensions':3,
                   'preparation':{'preparation_id':'test','max_tokens':512}, 'generation_preparation_id':'test'}
        with patch.object(embedding_audit,'settings',replace(embedding_audit.settings,database_url=self.url)), \
             patch.object(embedding_audit,'validate_profile',return_value=profile), \
             patch.object(embedding_audit,'local_request',return_value={'token_counts':[513]}):
            rows = list(embedding_audit.audit())
        report = next(row for row in rows if row['path']==self.event['file_path'])
        self.assertEqual(report['oversized_chunks'],2)
        self.assertEqual(report['incompatible_chunks'],0)
        self.assertFalse(report['outdated_preparation'])
        self.assertEqual(before,self.rows())

    def test_nul_text_is_cleaned_before_embedding_and_postgres_storage(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.run_file() runs.
        THEN nul text is cleaned before embedding and PostgreSQL storage.
        """
        self.chunks.side_effect = lambda *args: (text for text in ['', ' \t\n', '\x00\t\n', ' \tfirst\x00second\n\x00', '\ncafé\nthird\t'])
        result = runner.run_file(self.event, self.stop)
        self.assertEqual(result['status'], 'indexed', result)
        expected = ['first second', 'café\nthird']
        self.assertEqual([call.args[0] for call in self.embed.call_args_list], [[text] for text in expected])
        self.assertEqual(self.rows(), [('indexed', text) for text in expected])

    def test_oversized_embedding_persists_recovered_text_and_vectors(self):
        """
        GIVEN the RabbitMQ pipeline case configured with original.
        WHEN conn.execute() runs.
        THEN result['status'] equals 'indexed' and len() is greater than 1.
        """
        from shared.embedding_policy import EmbeddingInputTooLong
        original = 'résumé 日本語 😀 sentence. ' * 5
        self.chunks.side_effect = lambda *args: (text for text in [original])
        def embed(texts, *args, **kwargs):
            if any(len(text) > 30 for text in texts):
                raise EmbeddingInputTooLong('Input exceeds native limit')
            return [[float(len(text)), 1., 1.] for text in texts]
        self.embed.side_effect = embed
        result = runner.run_file(self.event, self.stop)
        self.assertEqual(result['status'], 'indexed', result)
        rows = self.rows()
        self.assertGreater(len(rows), 1)
        self.assertEqual(''.join(text for _, text in rows), original.strip())
        with psycopg.connect(self.url) as conn:
            pairs = conn.execute('SELECT t.chunk_text,c.embedding::text FROM indexing.index_vectors c '
                'JOIN indexing.index_text_chunks t ON t.document_id=c.document_id AND t.generation_id=c.generation_id AND t.chunk_index=c.chunk_index '
                'JOIN indexing.index_versions v ON v.id=c.index_id '
                "JOIN indexing.documents d ON d.id=c.document_id WHERE v.role='active' AND d.file_path=%s",
                (self.event['file_path'],)).fetchall()
        for text, vector in pairs:
            self.assertEqual(json.loads(vector)[0], len(text))

    def test_rebuild_stages_recovered_text_without_replacing_published_chunks(self):
        """
        GIVEN the RabbitMQ pipeline case configured with original.
        WHEN runner.run_file() runs.
        THEN runner.run_file(self.event, self.stop)['status'] equals 'indexed' and
          EmbeddingRebuildService(self.url).work_once() is true.
        """
        from app.services.embedding_rebuild_service import EmbeddingRebuildService
        from shared.embedding_policy import EmbeddingInputTooLong
        original = 'A sufficiently long sentence for splitting. ' * 3
        self.chunks.side_effect = lambda *args: (text for text in [original])
        self.assertEqual(runner.run_file(self.event, self.stop)['status'], 'indexed')
        before = self.rows()
        target = dict(route_type='local_fastembed', model_reference='test', vector_dimensions=3,
                      embedding_batch_size=8, preparation={'preparation_id':'test'}, generation_preparation_id='test')
        job_id, index_id = uuid4(), uuid4()
        with psycopg.connect(self.url) as conn:
            conn.execute("INSERT INTO indexing.index_versions(id,role,profile) VALUES (%s,'building',%s::jsonb)",(index_id,json.dumps(target)))
            conn.execute('INSERT INTO indexing.embedding_rebuild_jobs(id,index_id,target_profile,target_space,status) '
                         "VALUES (%s,%s,%s::jsonb,'test','queued')", (job_id, index_id, json.dumps(target)))
            conn.execute('INSERT INTO indexing.embedding_rebuild_items(job_id,document_id,source_generation_id) '
                         'SELECT %s,id,embedding_generation_id FROM indexing.documents WHERE file_path=%s',
                         (job_id, self.event['file_path']))
        def embed(texts, *args, **kwargs):
            if any(len(text) > 30 for text in texts):
                raise EmbeddingInputTooLong('Input exceeds native limit')
            return [[float(len(text)), 1., 1.] for text in texts]
        try:
            with patch('app.services.embedding_rebuild_service.validate_profile', return_value=target), \
                 patch.object(EmbeddingRebuildService, '_file_exists', return_value=True), \
                 patch('app.services.pipeline_steps._embed_local_batch', side_effect=embed):
                self.assertTrue(EmbeddingRebuildService(self.url).work_once())
            self.assertEqual(self.rows(), before)
            with psycopg.connect(self.url) as conn:
                rows = conn.execute('SELECT t.chunk_text,c.embedding::text FROM indexing.index_vectors c '
                                    'JOIN indexing.index_text_chunks t ON t.document_id=c.document_id AND t.generation_id=c.generation_id AND t.chunk_index=c.chunk_index '
                                    'WHERE c.index_id=%s ORDER BY c.chunk_index', (index_id,)).fetchall()
            self.assertGreater(len(rows), 1)
            self.assertEqual(''.join(text for text, _ in rows), original.strip())
            for text, vector in rows:
                self.assertEqual(json.loads(vector)[0], len(text))
        finally:
            with psycopg.connect(self.url) as conn:
                conn.execute('DELETE FROM indexing.embedding_rebuild_jobs WHERE id=%s', (job_id,))
                conn.execute('DELETE FROM indexing.index_versions WHERE id=%s', (index_id,))

    def test_provider_pause_is_durable_and_resume_preserves_run_and_counters(self):
        """
        GIVEN the RabbitMQ pipeline case configured with identifier and jobs.
        WHEN jobs.get() runs.
        THEN provider pause is durable and resume preserves run and counters.
        """
        identifier = uuid4()
        with psycopg.connect(self.url) as connection:
            connection.execute("INSERT INTO indexing.bulk_index_jobs(id,mode,status,roots,glob_patterns,upsert_count,completed_count,indexed_count) VALUES (%s,'force','running','[]','[]',2,1,1)", (identifier,))
        jobs = runner.BulkIndexJobService(self.url)
        jobs.pause_provider(identifier, 2, 'stale run')
        self.assertEqual(jobs.get(identifier).status, 'running')
        jobs.pause_provider(identifier, 1, 'Rate limit (429)')
        self.assertEqual(runner.BulkIndexJobService(self.url).get(identifier).status, 'paused')
        resumed = jobs.resume_provider(identifier)
        self.assertEqual((resumed.status, resumed.run_number, resumed.completed, resumed.indexed), ('running', 1, 1, 1))
        self.assertIsNone(resumed.error)
        jobs.cancel(identifier)
        jobs.pause_provider(identifier, 1, 'late rate limit')
        self.assertEqual(jobs.get(identifier).status, 'cancelled')

    def test_backoff_resume_clears_deadline_and_fences_old_worker_updates(self):
        """
        GIVEN the RabbitMQ pipeline case configured with identifier and jobs.
        WHEN jobs.get() runs.
        THEN backoff resume clears deadline and fences old worker updates.
        """
        identifier = uuid4()
        with psycopg.connect(self.url) as connection:
            connection.execute("INSERT INTO indexing.bulk_index_jobs(id,mode,status,roots,glob_patterns,upsert_count,completed_count,indexed_count) VALUES (%s,'force','running','[]','[]',2,1,1)", (identifier,))
        jobs = runner.BulkIndexJobService(self.url)
        jobs.backoff(identifier, 1, 0, 3600)
        self.assertEqual(jobs.get(identifier).status, 'backoff')
        resumed = jobs.resume_provider(identifier)
        self.assertEqual((resumed.status, resumed.retry_epoch, resumed.run_number, resumed.indexed), ('running', 1, 1, 1))
        jobs.backoff(identifier, 1, 0, 3600)
        self.assertEqual(jobs.get(identifier).status, 'running')
        jobs.backoff(identifier, 1, 1, 60)
        self.assertEqual(jobs.get(identifier).status, 'backoff')
        with psycopg.connect(self.url) as connection:
            connection.execute("UPDATE indexing.bulk_index_jobs SET retry_after_at=now()-interval '1 second' WHERE id=%s", (identifier,))
        self.assertEqual((jobs.get(identifier).status, jobs.get(identifier).retry_epoch), ('running', 1))
        jobs.backoff(identifier, 1, 1, 600)
        jobs.cancel(identifier)
        self.assertEqual(jobs.get(identifier).status, 'cancelled')

    def test_console_persists_limit(self):
        """GIVEN a migrated installation WHEN an administrator saves a limit THEN subsequent requests show only the last valid value."""
        from fastapi.testclient import TestClient
        from console.main import app
        from shared.file_size_policy import read_limit_mb, save_limit_mb
        from tests.console_auth_fixtures import administrator_session, confirmed_native_audit
        with psycopg.connect(self.url) as conn:
            self.assertEqual(read_limit_mb(conn), 100)
        route = '/admin/indexing/file-size-limit'
        try:
            with (patch.dict(os.environ, DATABASE_URL=self.url, CONSOLE_PUBLIC_URL='https://testserver'),
                  administrator_session(), confirmed_native_audit(),
                  patch('console.main.read_state', return_value=('complete', 1, {})),
                  patch('console.main.identity_bootstrap_service') as bootstrap):
                bootstrap.return_value.get_state.return_value.setup_required = False
                with TestClient(app) as client:
                    self.assertIn('value="100"', client.get(route).text)
                    self.assertIn('File size limit saved', client.post(route, data={'max_file_size_mb': '123'}).text)
                    self.assertIn('positive whole number', client.post(route, data={'max_file_size_mb': '-1'}).text)
                    self.assertIn('value="123"', client.get(route).text)
        finally:
            with psycopg.connect(self.url) as conn:
                save_limit_mb(conn, '100')

    def test_growth_discards_partial_chunks_and_retry_state(self):
        """GIVEN a file with staged chunks WHEN the source exceeds its cap THEN cleanup leaves a durable skip without partial search results."""
        from shared.file_size_policy import FileTooLarge
        def grows(*args):
            """Deliver enough text to persist a chunk before signaling source growth."""
            yield 'first'
            yield 'second'
            raise FileTooLarge(100_000_001, 100_000_000)
        self.chunks.side_effect = grows
        result = runner.run_file(self.event, self.stop)
        self.assertEqual(result['reason'], 'file_too_large')
        self.assertGreater(self.embed.call_count, 0)
        self.assertEqual(self.rows(), [])
        with psycopg.connect(self.url) as conn:
            self.assertIsNone(conn.execute('SELECT 1 FROM indexing.file_retry_state WHERE file_path=%s',
                                           (self.event['file_path'],)).fetchone())
        self.assertEqual(runner.run_file(self.event, self.stop), result)

    def test_oversize_skip_removes_search_results_and_a_smaller_file_returns(self):
        """GIVEN indexed text and a queued forced update
        WHEN the limit is lowered before delivery, then the file shrinks
        THEN the skip removes old chunks once and a later event indexes it again.
        """
        from tempfile import TemporaryDirectory
        from app.services.pipeline_steps import _normalize_file_change
        from shared.file_size_policy import read_limit_mb, save_limit_mb
        with TemporaryDirectory() as directory, patch.object(runner, '_normalize_file_change', _normalize_file_change):
            source = Path(directory) / 'large.txt'
            self.event['file_path'] = str(source)
            source.write_bytes(b'small')
            self.assertEqual(runner.run_file(self.event, self.stop)['status'], 'indexed')
            with source.open('ab') as output:
                output.truncate(1_000_001)
            queued = {**self.event, 'message_id': str(uuid4()), 'force_reindex': True}
            with psycopg.connect(self.url) as conn:
                original = read_limit_mb(conn)
                save_limit_mb(conn, '1')
            try:
                with patch.object(runner, '_resolve_file_type', side_effect=AssertionError('parsed oversized file')):
                    result = runner.run_file(queued, self.stop)
                    self.assertEqual((result['status'], result['size_bytes'], result['limit_bytes']),
                                     ('skipped', 1_000_001, 1_000_000))
                    self.assertEqual(runner.run_file(queued, self.stop), result)
                self.assertEqual(source.stat().st_size, 1_000_001)
                self.assertEqual(self.rows(), [])
                self.assertEqual(self.embed.call_count, 2)
                source.write_text('small again')
                update = {**self.event, 'message_id': str(uuid4())}
                self.assertEqual(runner.run_file(update, self.stop)['status'], 'indexed')
                source.unlink()
                result = runner.run_file({**update, 'message_id': str(uuid4())}, self.stop)
                self.assertEqual(result['status'], 'failed')
                self.assertTrue(self.rows())
            finally:
                with psycopg.connect(self.url) as conn:
                    save_limit_mb(conn, str(original))

    def test_oversize_skip_completes_folder_job_once(self):
        """GIVEN the last file in a forced scan WHEN its size exceeds the limit THEN two deliveries yield one completed skip."""
        job, scan = uuid4(), uuid4()
        with psycopg.connect(self.url) as conn:
            conn.execute("INSERT INTO indexing.bulk_index_jobs(id,scan_id,mode,status,roots,glob_patterns,upsert_count,discovery_completed_at) "
                         "VALUES (%s,%s,'force','running','[]','[]',1,now())", (job, scan))
        event = {**self.event, 'bulk_job_id': str(job), 'bulk_scan_id': str(scan), 'bulk_run_number': 1}
        with patch.object(runner, '_normalize_file_change', return_value={**event, 'source_size_bytes': 100_000_001}):
            first = runner.run_file(event, self.stop)
            self.assertEqual(first['reason'], 'file_too_large')
            runner.run_file(event, self.stop)
        with psycopg.connect(self.url) as conn:
            self.assertEqual(conn.execute("SELECT status,completed_count,skipped_count,failed_count FROM indexing.bulk_index_jobs "
                                          "WHERE id=%s", (job,)).fetchone(), ('completed', 1, 1, 0))
        self.embed.assert_not_called()

    def test_commit_then_redelivery_skips_all_stages(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.run_file() runs.
        THEN commit then redelivery skips all stages.
        """
        first = runner.run_file(self.event, self.stop)
        self.assertEqual(first['status'], 'indexed')
        self.assertEqual(runner.run_file(self.event, self.stop), first)
        self.assertEqual(self.embed.call_count, 2)
        contexts = [call.args[3] for call in self.embed.call_args_list]
        self.assertEqual([c['embedding_request_id'] for c in contexts],
                         [f"{c['generation_id']}:{i}" for i, c in enumerate(contexts)])
        self.assertEqual(self.rows(), [('indexed', 'first'), ('indexed', 'second')])

    def test_interruption_keeps_saved_chunk_and_has_no_receipt(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN get_message_result() runs.
        THEN interruption keeps saved chunk and has no receipt.
        """
        def chunks(*args):
            yield 'first'
            self.stop.set()
            yield 'second'
        self.chunks.side_effect = chunks
        with self.assertRaises(runner.DeliveryLost):
            runner.run_file(self.event, self.stop)
        self.assertEqual(self.rows(), [('partial', 'first')])
        self.assertIsNone(runner.BulkIndexJobService(self.url).get_message_result(self.event))

    def test_no_text_is_skipped_and_receipt_prevents_reprocessing(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.run_file() runs.
        THEN no text is skipped and receipt prevents reprocessing.
        """
        self.chunks.side_effect = runner.NoExtractableText('Docling returned no chunk text')
        result = runner.run_file(self.event, self.stop)
        self.assertEqual(result['status'], 'skipped')
        self.assertEqual(result['reason'], 'no_text')
        self.assertEqual(runner.run_file(self.event, self.stop), result)
        self.embed.assert_not_called()
        self.assertEqual(self.chunks.call_count, 1)
        self.assertEqual(self.rows(), [])

    def test_parser_failure_keeps_useful_chunks_and_records_failure(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.run_file() runs.
        THEN parser failure keeps useful chunks and records failure.
        """
        def chunks(*args):
            yield 'first'
            raise ValueError('broken remainder')
        self.chunks.side_effect = chunks
        self.assertEqual(runner.run_file(self.event, self.stop)['status'], 'failed')
        self.assertEqual(self.rows(), [('partial', 'first')])

    def test_docling_partial_success_saves_chunks_and_receipt(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN DoclingApiClient().iter_chunks() runs.
        THEN Docling partial success saves chunks and receipt.
        """
        from app.dataservices.docling_api_client import DoclingApiClient
        def post(url, path, fields, artifact):
            artifact.write(b'{"documents":[{"status":"partial_success"}],"chunks":[{"text":"first"},{"text":"second"}]}')
            return 200, ''
        self.chunks.side_effect = lambda *args: DoclingApiClient().iter_chunks('file.pdf')
        with patch.object(DoclingApiClient, '_post_multipart', side_effect=post), \
             patch('app.dataservices.docling_api_client.DoclingOcrSettings.effective', return_value=True), \
             patch('app.dataservices.docling_api_client.DoclingEnrichmentSettings.effective', return_value={'code':False,'formula':False}):
            result = runner.run_file(self.event, self.stop)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('partial_success', result['error'])
        self.assertEqual(self.rows(), [('partial', 'first'), ('partial', 'second')])
        self.assertEqual(runner.run_file(self.event, self.stop), result)
        self.assertEqual(self.embed.call_count, 2)

    def test_crash_before_receipt_can_reprocess_without_duplicate_chunks(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN self.rows() runs.
        THEN runner.run_file(self.event, self.stop)['status'] equals 'indexed' and len()
          equals 2.
        """
        with patch.object(runner.BulkIndexJobService, 'record_message_result', side_effect=RuntimeError('crash')):
            with self.assertRaisesRegex(RuntimeError, 'crash'):
                runner.run_file(self.event, self.stop)
        self.assertEqual(runner.run_file(self.event, self.stop)['status'], 'indexed')
        self.assertEqual(len(self.rows()), 2)

    def test_update_delete_and_replayed_update_do_not_resurrect_file(self):
        """
        GIVEN the RabbitMQ pipeline case configured with delete.
        WHEN runner.run_file() runs.
        THEN runner.run_file(delete, self.stop)['status'] equals 'deleted' and
          self.rows() equals [].
        """
        runner.run_file(self.event, self.stop)
        delete = {**self.event, 'message_id': str(uuid4()), 'operation': 'delete'}
        self.assertEqual(runner.run_file(delete, self.stop)['status'], 'deleted')
        runner.run_file(self.event, self.stop)
        self.assertEqual(self.rows(), [])

    def test_buffer_limit_stops_before_embedding(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.run_file() runs.
        THEN buffer limit stops before embedding.
        """
        with patch.dict(os.environ, PIPELINE_BUFFER_BYTES='1'):
            self.assertEqual(runner.run_file(self.event, self.stop)['status'], 'failed')
        self.embed.assert_not_called()

    def test_slow_embedding_stops_parsing_and_same_path_but_other_paths_proceed(self):
        """
        GIVEN the RabbitMQ pipeline case configured with caller and parsed.
        WHEN self.rows() runs.
        THEN slow embedding stops parsing and same path but other paths proceed.
        """
        entered, release = threading.Event(), threading.Event()
        caller = threading.local()
        parsed = []
        def chunks(request, heartbeat):
            caller.path = request['event']['file_path']
            parsed.append(caller.path)
            yield 'first'
            # The first chunk must already be saved before reading another.
            if caller.path == self.event['file_path']:
                self.assertEqual(len(self.rows()), 1)
            yield 'second'
        def embed(*args, **kwargs):
            if caller.path == self.event['file_path'] and not release.is_set():
                entered.set()
                if not release.wait(10):
                    raise TimeoutError('test gate')
            return [[.1, .2, .3]]
        self.chunks.side_effect, self.embed.side_effect = chunks, embed
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(runner.run_file, self.event, self.stop)
            try:
                self.assertTrue(entered.wait(5))
                from app.services.index_version_service import INDEXING_GATE
                with psycopg.connect(self.url) as control:
                    self.assertTrue(control.execute('SELECT pg_try_advisory_xact_lock(%s)', (INDEXING_GATE,)).fetchone()[0])
                same = pool.submit(runner.run_file, self.event, self.stop)
                other = {**self.event, 'message_id': str(uuid4()), 'file_path': '/test/' + str(uuid4())}
                self.assertEqual(pool.submit(runner.run_file, other, self.stop).result(5)['status'], 'indexed')
                self.assertFalse(same.done())
                self.assertEqual(parsed.count(self.event['file_path']), 1)
                self.assertEqual(self.rows(), [])
            finally:
                release.set()
            self.assertEqual(first.result(5)['status'], 'indexed')
            self.assertEqual(same.result(5)['status'], 'indexed')

    def test_delete_during_embedding_cannot_resurrect_file(self):
        """GIVEN a deletion during inference WHEN the delayed vector returns THEN the document stays absent."""
        def remove(*args, **kwargs):
            """Simulate scan reconciliation deleting this document on its independent connection."""
            from app.services.index_version_service import INDEXING_GATE
            with psycopg.connect(self.url) as conn:
                self.assertTrue(conn.execute('SELECT pg_try_advisory_xact_lock(%s)', (INDEXING_GATE,)).fetchone()[0])
                runner.PersistenceService(connection=conn).delete_document(self.event['file_path'])
            return [[.1, .2, .3]]

        self.embed.side_effect = remove
        with self.assertRaises(runner.IndexTargetChanged):
            runner.run_file(self.event, self.stop)
        with psycopg.connect(self.url) as conn:
            self.assertIsNone(conn.execute('SELECT id FROM indexing.documents WHERE file_path=%s',
                                           (self.event['file_path'],)).fetchone())
            self.assertIsNone(runner.BulkIndexJobService(connection=conn).get_message_result(self.event))

    def test_cancel_during_embedding_discards_returned_vector(self):
        """GIVEN a running folder job WHEN cancelled during inference THEN no returned vector becomes searchable."""
        job, scan = uuid4(), uuid4()
        event = {**self.event, 'bulk_job_id': str(job), 'bulk_scan_id': str(scan), 'bulk_run_number': 1}
        with psycopg.connect(self.url) as conn:
            conn.execute("INSERT INTO indexing.bulk_index_jobs(id,scan_id,mode,status,roots,glob_patterns) "
                         "VALUES (%s,%s,'force','running','[]','[]')", (job,scan))
        def cancel(*args, **kwargs):
            """Deliver a cancellation before inference returns to the file worker."""
            with psycopg.connect(self.url) as conn:
                conn.execute("UPDATE indexing.bulk_index_jobs SET status='cancel_requested' WHERE id=%s",(job,))
            return [[.1, .2, .3]]

        self.embed.side_effect = cancel
        self.assertEqual(runner.run_file(event, self.stop)['status'], 'cancelled')
        self.assertEqual(self.rows(), [])

    def test_index_switch_during_embedding_retries_without_publishing(self):
        """GIVEN an in-flight file WHEN the active index switches THEN its old vectors and receipt are never published."""
        from app.services.index_version_service import INDEXING_GATE
        replacement = uuid4()
        def switch(*args, **kwargs):
            """Switch the active index on a second connection before returning the delayed model response."""
            with psycopg.connect(self.url) as conn:
                self.assertTrue(conn.execute('SELECT pg_try_advisory_xact_lock(%s)', (INDEXING_GATE,)).fetchone()[0])
                old, profile = conn.execute("UPDATE indexing.index_versions SET role='prior' WHERE role='active' RETURNING id,profile").fetchone()
                conn.execute("INSERT INTO indexing.index_versions(id,role,profile) VALUES (%s,'active',%s)",
                             (replacement, psycopg.types.json.Jsonb(profile)))
                self.addCleanup(restore, old)
            return [[.1, .2, .3]]

        def restore(old):
            """Restore the shared fixture's active index after verifying the replacement."""
            with psycopg.connect(self.url) as conn:
                conn.execute('DELETE FROM indexing.index_versions WHERE id=%s', (replacement,))
                conn.execute("UPDATE indexing.index_versions SET role='active' WHERE id=%s", (old,))

        self.embed.side_effect = switch
        with self.assertRaises(runner.IndexTargetChanged):
            runner.run_file(self.event, self.stop)
        with psycopg.connect(self.url) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM indexing.index_vectors WHERE index_id=%s",
                                          (replacement,)).fetchone()[0], 0)
            self.assertIsNone(runner.BulkIndexJobService(connection=conn).get_message_result(self.event))
        self.embed.side_effect = None
        retried = runner.run_file(self.event, self.stop)
        self.assertEqual(retried['status'], 'indexed')
        self.assertEqual(runner.run_file(self.event, self.stop), retried)
        with psycopg.connect(self.url) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM indexing.index_vectors WHERE index_id=%s',
                                          (replacement,)).fetchone()[0], 2)

    def test_transient_embedding_failure_retries_the_current_chunk(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN runner.run_file() runs.
        THEN transient embedding failure retries the current chunk.
        """
        self.embed.side_effect = [HTTPError('http://test', 503, '', {}, None),
                                  [[.1, .2, .3]], [[.1, .2, .3]]]
        with patch.object(self.stop, 'wait', return_value=False):
            self.assertEqual(runner.run_file(self.event, self.stop)['status'], 'indexed')
        self.assertEqual(self.embed.call_count, 3)
        self.assertEqual(self.embed.call_args_list[0].args[0], self.embed.call_args_list[1].args[0])

    def test_local_capacity_wait_does_not_consume_retry_budget(self):
        """
        GIVEN the RabbitMQ pipeline case configured with budget.
        WHEN runner.run_file() runs.
        THEN local capacity wait does not consume retry budget.
        """
        self.embed.side_effect = [runner.EmbeddingCapacityBusy('busy'),
                                  [[.1, .2, .3]], [[.1, .2, .3]]]
        budget = runner.RetryBudget(self.event['file_path'])
        with patch.object(self.stop, 'wait', return_value=False):
            self.assertEqual(runner.run_file(self.event, self.stop, budget)['status'], 'indexed')
        self.assertEqual(budget.failures, 0)
        self.assertEqual(self.embed.call_count, 3)

    def test_continuous_capacity_contention_pauses_and_can_resume(self):
        """GIVEN delivery loss during saturation WHEN the replay also cannot obtain a slot THEN Indexing explains the pause and Resume finishes the same file."""
        jobs = runner.BulkIndexJobService(self.url)
        identifier, scan = uuid4(), uuid4()
        with psycopg.connect(self.url) as conn:
            conn.execute("INSERT INTO indexing.bulk_index_jobs(id,scan_id,mode,status,roots,glob_patterns,upsert_count) "
                         "VALUES (%s,%s,'force','running','[]','[]',1)", (identifier, scan))
        self.event.update(bulk_job_id=str(identifier), bulk_run_number=1, bulk_scan_id=str(scan))
        self.embed.side_effect = runner.EmbeddingCapacityBusy('busy')
        with patch.object(self.stop, 'wait', return_value=True), self.assertRaises(runner.DeliveryLost):
            runner.run_file(self.event, self.stop)
        self.assertIsNone(jobs.get_message_result(self.event))
        self.embed.side_effect = [runner.EmbeddingCapacityBusy('busy')] * 2 + [[[.1, .2, .3]]] * 2
        observed = []

        def resume_when_paused(seconds):
            """Simulate the administrator observing a durable pause and choosing Resume."""
            job = jobs.get(identifier)
            if job.status == 'paused':
                observed.append(job.error)
                jobs.resume_provider(identifier)
            return False

        with patch.object(runner, 'monotonic', side_effect=[0, runner.LOCAL_EMBED_TIMEOUT_SECONDS]), \
             patch.object(self.stop, 'wait', side_effect=resume_when_paused):
            self.assertEqual(runner.run_file(self.event, self.stop)['status'], 'indexed')
        self.assertEqual(len(observed), 1)
        self.assertIn('FastEmbed', observed[0])
        self.assertEqual((jobs.get(identifier).run_number, jobs.get(identifier).indexed), (1, 1))

    def test_upgrade_only_stops_reviewed_run_numbers(self):
        """GIVEN a reviewed run WHEN it is resumed during confirmation THEN stale consent changes nothing and fresh consent fences redelivery."""
        maintenance = runpy.run_path('deployment/windows-installer/indexing_maintenance.py')['main']
        jobs = runner.BulkIndexJobService(self.url)
        identifier = uuid4()
        with psycopg.connect(self.url) as conn:
            conn.execute("INSERT INTO indexing.bulk_index_jobs(id,mode,status,roots,glob_patterns) "
                         "VALUES (%s,'force','running','[]','[]')", (identifier,))
        with patch.dict(maintenance.__globals__, settings=replace(runner.settings, database_url=self.url)):
            reviewed = [run['Key'] for run in maintenance(None)]
            self.assertIn(f'{identifier}/1', reviewed)
            jobs.cancel(identifier)
            jobs.resume(identifier)
            outstanding = maintenance(reviewed)
            self.assertIn(f'{identifier}/2', [run['Key'] for run in outstanding])
            self.assertEqual(jobs.get(identifier).status, 'queued')
            self.assertEqual(maintenance([run['Key'] for run in outstanding]), [])
        self.event.update(bulk_job_id=str(identifier), bulk_run_number=2)
        self.assertEqual(runner.run_file(self.event, self.stop)['status'], 'cancelled')
        self.assertEqual(jobs.get(identifier).status, 'cancelled')


@unittest.skipUnless(os.environ.get('RABBITMQ_TEST_URL'), 'isolated RabbitMQ vhost required')
class BrokerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ['RABBITMQ_TEST_URL']
        if not url.endswith('/pipeline-test'):
            raise RuntimeError('Use the isolated pipeline-test vhost')
        self.env = patch.dict(os.environ, RABBITMQ_URL=url)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.publisher = await Publisher().__aenter__()
        self.addAsyncCleanup(self.publisher.__aexit__)
        self.connection = await aio_pika.connect(url)
        self.addAsyncCleanup(self.connection.close)
        self.channel = await self.connection.channel()
        await self.channel.set_qos(prefetch_count=1)
        self.queue = await self.channel.get_queue(file_queue('/ordered'))
        await self.queue.purge()

    async def test_prefetch_backpressure_ordering_and_redelivery(self):
        """
        GIVEN the RabbitMQ pipeline case configured with received.
        WHEN received.get() runs.
        THEN json.loads(first.body)['operation'] equals 'update' and
          asyncio.TimeoutError is raised.
        """
        received = asyncio.Queue()
        await self.queue.consume(received.put)
        for operation in ('update', 'delete'):
            await self.publisher.file({'message_id': str(uuid4()), 'file_path': '/ordered', 'operation': operation})
        first = await asyncio.wait_for(received.get(), 5)
        self.assertEqual(json.loads(first.body)['operation'], 'update')
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(received.get(), .2)
        await self.channel.close()  # crash before acknowledgement
        channel = await self.connection.channel()
        queue = await channel.get_queue(self.queue.name)
        await channel.set_qos(prefetch_count=1)
        await queue.consume(received.put)
        replay = await asyncio.wait_for(received.get(), 5)
        self.assertEqual(replay.message_id, first.message_id)
        self.assertTrue(replay.redelivered)
        await replay.ack()
        second = await asyncio.wait_for(received.get(), 5)
        self.assertEqual(json.loads(second.body)['operation'], 'delete')
        await second.ack()

    async def test_mandatory_publish_rejects_unroutable_task(self):
        """
        GIVEN the RabbitMQ pipeline fixtures used by this case.
        WHEN self.publisher.publish() runs.
        THEN mandatory publish rejects unroutable task.
        """
        with self.assertRaises(aio_pika.exceptions.DeliveryError):
            await self.publisher.publish('missing-' + str(uuid4()), {'message_id': str(uuid4())})

    async def test_stopping_four_busy_consumers_preserves_the_backlog(self):
        """GIVEN four busy shards WHEN maintenance closes the workers THEN every delivery returns and all queued IDs survive."""
        expected = {}
        workers = []
        for shard in range(4):
            name = f'rokorag.files.{shard}'
            channel = await self.connection.channel()
            workers.append(channel)
            await channel.set_qos(prefetch_count=1)
            queue = await channel.get_queue(name)
            await queue.purge()
            received = asyncio.Queue()
            await queue.consume(received.put)
            expected[name] = {str(uuid4()) for _ in range(3)}
            for identifier in expected[name]:
                await self.publisher.publish(name, {'message_id': identifier})
            await asyncio.wait_for(received.get(), 5)
        await asyncio.gather(*(worker.close() for worker in workers))
        for name, identifiers in expected.items():
            queue = await self.channel.declare_queue(name, passive=True)
            self.assertEqual(queue.declaration_result.consumer_count, 0)
            restored = set()
            async with queue.iterator() as deliveries:
                for _ in identifiers:
                    message = await asyncio.wait_for(anext(deliveries), 5)
                    restored.add(message.message_id)
                    await message.ack()
            self.assertEqual(restored, identifiers)

    async def test_single_active_consumer_fails_over_without_advancing_task(self):
        """
        GIVEN the RabbitMQ pipeline case configured with channel and queue.
        WHEN standby.empty() runs.
        THEN single active consumer fails over without advancing task.
        """
        active, standby = asyncio.Queue(), asyncio.Queue()
        await self.queue.consume(active.put)
        channel = await self.connection.channel()
        await channel.set_qos(prefetch_count=1)
        queue = await channel.get_queue(self.queue.name)
        await queue.consume(standby.put)
        await self.publisher.file({'message_id': str(uuid4()), 'file_path': '/ordered', 'operation': 'update'})
        original = await asyncio.wait_for(active.get(), 5)
        self.assertTrue(standby.empty())
        await self.channel.close()
        replay = await asyncio.wait_for(standby.get(), 5)
        self.assertEqual(replay.message_id, original.message_id)
        await replay.ack()
