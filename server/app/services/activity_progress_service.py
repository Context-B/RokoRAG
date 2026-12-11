"""Publish file stages through ActivityProgress and query recent_activity_progress for the Console. Both use PostgreSQL for best-effort telemetry."""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import logging
from threading import Lock

import psycopg
from psycopg.rows import dict_row
from app.core.config import settings
from shared.rabbitmq import queue_count

logger = logging.getLogger(__name__)
TERMINAL = {'Completed', 'Parsed', 'Skipped', 'No text', 'Unsupported', 'Attempt failed', 'Failed', 'Cancelled', 'Partial'}


class ActivityProgress:
    def __init__(self, context, event):
        self.context, self.event = context, event
        self.details = {'stage': 'Reading'}
        self.lock = Lock()

    def report(self, details):
        with self.lock:
            if self.details['stage'] in TERMINAL:
                return dict(self.details)
            self.details.update(details)
            self._write()
            return dict(self.details)

    def touch(self):
        with self.lock:
            self._write()
            return dict(self.details)

    def _write(self):
        if not self.context.get('workflow_id'):
            return
        try:
            with psycopg.connect(settings.database_url, connect_timeout=3, options='-c statement_timeout=3000') as c:
                c.execute('''INSERT INTO indexing.activity_progress
                    (workflow_id,run_id,activity_id,attempt,file_path,bulk_job_id,stage,parser,completed_chunks,chunk_count,detail,finished_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN now() END)
                    ON CONFLICT (workflow_id,run_id,activity_id) DO UPDATE SET
                      attempt=EXCLUDED.attempt, stage=EXCLUDED.stage, parser=EXCLUDED.parser,
                      completed_chunks=EXCLUDED.completed_chunks, chunk_count=EXCLUDED.chunk_count, detail=EXCLUDED.detail,
                      started_at=CASE WHEN activity_progress.attempt < EXCLUDED.attempt THEN now() ELSE activity_progress.started_at END,
                      stage_started_at=CASE WHEN activity_progress.attempt < EXCLUDED.attempt OR activity_progress.stage <> EXCLUDED.stage
                          THEN now() ELSE activity_progress.stage_started_at END,
                      updated_at=now(), finished_at=EXCLUDED.finished_at
                    WHERE activity_progress.attempt <= EXCLUDED.attempt''',
                    (self.context['workflow_id'],self.context['workflow_run_id'],self.context['activity_id'],
                     self.context['activity_attempt'],self.event['file_path'],self.event.get('bulk_job_id'),
                     self.details['stage'],self.details.get('parser'),self.details.get('completed_chunks'),
                     self.details.get('chunk_count'),self.details.get('detail'),self.details['stage'] in TERMINAL))
                c.execute("DELETE FROM indexing.activity_progress WHERE updated_at < now() - interval '7 days'")
        except psycopg.Error as error:
            logger.warning('Activity progress unavailable (%s).', type(error).__name__)


def recent_activity_progress():
    with psycopg.connect(settings.database_url, connect_timeout=3, options='-c statement_timeout=3000', row_factory=dict_row) as c:
        rows = c.execute('''SELECT file_path, workflow_id, bulk_job_id, attempt, stage, parser, completed_chunks, chunk_count, detail,
            EXTRACT(EPOCH FROM COALESCE(finished_at,now())-started_at)::int AS elapsed_seconds,
            EXTRACT(EPOCH FROM COALESCE(finished_at,now())-stage_started_at)::int AS stage_seconds,
            EXTRACT(EPOCH FROM now()-updated_at)::int AS seconds_since_update,
            finished_at IS NULL AND updated_at < now()-interval '90 seconds' AS stale
            FROM indexing.activity_progress WHERE finished_at IS NULL OR updated_at > now()-interval '15 minutes'
            ORDER BY (finished_at IS NULL) DESC, updated_at DESC LIMIT %s''', (queue_count(),)).fetchall()
    return {'items': rows}
