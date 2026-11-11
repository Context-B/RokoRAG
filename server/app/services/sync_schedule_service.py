# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import asyncio
import logging
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row
from app.core.config import settings
from app.services.index_start_service import start_index, IndexStartError
from shared.sync_schedule import SyncSchedule

logger=logging.getLogger(__name__)


class SyncScheduleService:
    def __init__(self, database_url=None):
        self.database_url=database_url or settings.database_url

    def get(self, folder_id):
        with psycopg.connect(self.database_url,row_factory=dict_row) as c:
            if not c.execute('SELECT id FROM crawl.folders WHERE id=%s',(folder_id,)).fetchone():
                raise KeyError('Watched folder not found.')
            return c.execute('SELECT * FROM indexing.sync_schedules WHERE folder_id=%s',(folder_id,)).fetchone() or {}

    def save(self, folder_id, config):
        now=datetime.now(timezone.utc)
        next_run=config.next_times(now)[0]
        with psycopg.connect(self.database_url) as c:
            if not c.execute('SELECT id FROM crawl.folders WHERE id=%s FOR KEY SHARE',(folder_id,)).fetchone():
                raise KeyError('Watched folder not found.')
            c.execute('INSERT INTO indexing.sync_schedules(folder_id,config,enabled,anchor_at,next_run_at) '
                      'VALUES(%s,%s::jsonb,%s,%s,%s) ON CONFLICT(folder_id) DO UPDATE SET '
                      'config=excluded.config,enabled=excluded.enabled,anchor_at=excluded.anchor_at,'
                      'next_run_at=excluded.next_run_at,last_error=NULL,last_result=NULL,updated_at=now()',
                      (folder_id,config.model_dump_json(),config.enabled,now,next_run))
        return self.get(folder_id)

    def delete(self, folder_id):
        with psycopg.connect(self.database_url) as c:
            c.execute('DELETE FROM indexing.sync_schedules WHERE folder_id=%s',(folder_id,))
        return {'removed':True}

    def tick(self, start=start_index, now=None):
        now=now or datetime.now(timezone.utc)
        # One claimed occurrence per tick invocation; repeat from the async loop.
        with psycopg.connect(self.database_url,row_factory=dict_row) as c:
            row=c.execute('SELECT * FROM indexing.sync_schedules WHERE enabled AND next_run_at<=%s '
                          'ORDER BY next_run_at FOR UPDATE SKIP LOCKED LIMIT 1',(now,)).fetchone()
            if not row:
                return False
            config=SyncSchedule.model_validate(row['config'])
            next_run=config.next_times(now,anchor=row['anchor_at'],count=1)[0]
            # Commit the occurrence before calling the existing producer. No replay backlog.
            c.execute('UPDATE indexing.sync_schedules SET next_run_at=%s,last_attempt_at=%s,'
                      "last_result='Submitting',last_error=NULL WHERE folder_id=%s",
                      (next_run,now,row['folder_id']))
        error=None
        if (now-row['next_run_at']).total_seconds() >= 60:
            result='Skipped missed occurrence'
        else:
            try:
                start(row['folder_id'])
                result='Sync queued'
            except IndexStartError as exc:
                result='Skipped' if exc.status_code == 409 else 'Submission failed'
                error=str(exc)
                if exc.status_code != 409:
                    logger.exception('Scheduled Sync submission failed for folder %s',row['folder_id'])
            except Exception as exc:
                result='Submission failed'
                error=str(exc)
                logger.exception('Scheduled Sync failed for folder %s',row['folder_id'])
        with psycopg.connect(self.database_url) as c:
            c.execute('UPDATE indexing.sync_schedules SET last_result=%s,last_error=%s '
                      'WHERE folder_id=%s AND next_run_at=%s AND last_attempt_at=%s',
                      (result,error,row['folder_id'],next_run,now))
        return True


async def run_scheduler(shutdown):
    service=SyncScheduleService()
    while not shutdown.is_set():
        try:
            if await asyncio.to_thread(service.tick):
                continue
        except Exception:
            logger.exception('Sync scheduler check failed; retrying in 15 seconds')
        try:
            await asyncio.wait_for(shutdown.wait(),15)
        except asyncio.TimeoutError:
            pass
