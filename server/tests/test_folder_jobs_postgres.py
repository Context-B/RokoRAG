# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Run against an isolated, empty database named rokorag_pipeline_test_* only."""
import pytest
import os
from pathlib import Path
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import psycopg
from psycopg.conninfo import conninfo_to_dict
from app.dataservices.crawl_scope_service import CrawlFolder,CrawlScope
from app.services.bulk_index_job_service import BulkIndexJobService


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get('PIPELINE_TEST_DATABASE_URL'),'Requires isolated PostgreSQL')
class FolderJobDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url=os.environ['PIPELINE_TEST_DATABASE_URL']
        if not conninfo_to_dict(cls.url)['dbname'].startswith('rokorag_pipeline_test_'):
            raise RuntimeError('Refusing non-test database')
        with psycopg.connect(cls.url) as c:
            c.execute('CREATE EXTENSION IF NOT EXISTS vector; CREATE SCHEMA crawl; CREATE TABLE crawl.storage_sources(id uuid PRIMARY KEY,display_name text,is_active boolean); CREATE TABLE crawl.folders(id uuid PRIMARY KEY,folder_path text,is_active boolean,source_id uuid)')
            c.execute(Path('deployment/sql/migrations/crawl/011_sync_retry_policy.sql').read_text().split('-- migrate:down')[0])
            from tests.index_version_fixtures import install_ai_schema
            install_ai_schema(c)
            migrations=sorted(Path('deployment/sql/migrations/indexing').glob('*.sql'))
            for p in migrations:
                if p.name < '017': c.execute(p.read_text().split('-- migrate:down')[0])
            cls.source,cls.first,cls.second=uuid4(),uuid4(),uuid4()
            c.execute("INSERT INTO crawl.storage_sources VALUES(%s,'Source',true)",(cls.source,))
            for folder,path in ((cls.first,'A'),(cls.second,'B')):
                c.execute('INSERT INTO crawl.folders VALUES(%s,%s,true,%s)',(folder,path,cls.source))
            # Old single-folder jobs backfill; multi-folder totals are not misattributed.
            import json
            cls.legacy=uuid4()
            scope=[dict(folder_id=str(cls.first),is_active=True)]
            c.execute("INSERT INTO indexing.bulk_index_jobs(id,workflow_id,mode,status,roots,glob_patterns,folder_scopes) VALUES(%s,%s,'force','completed','[]','[]',%s::jsonb)",(cls.legacy,str(cls.legacy),json.dumps(scope)))
            for p in migrations:
                if p.name.startswith('019'):
                    scan=uuid4()
                    c.execute('UPDATE indexing.bulk_index_jobs SET scan_id=%s,unchanged_count=3 WHERE id=%s',(scan,cls.legacy))
                    for result in ({'status':'unchanged'},{'status':'skipped','reason':'no_text'},{'status':'skipped'}):
                        c.execute('INSERT INTO indexing.file_task_results(message_id,file_path,job_id,scan_id,result) VALUES(%s,%s,%s,%s,%s::jsonb)',(uuid4(),'/legacy',cls.legacy,scan,json.dumps(result)))
                if p.name >= '017': c.execute(p.read_text().split('-- migrate:down')[0])
        cls.jobs=BulkIndexJobService(cls.url)

    def test_migration_concurrency_latest_totals_and_cancel_isolation(self):
        """
        GIVEN the folder jobs PostgreSQL fixtures used by this case.
        WHEN self.jobs.get() runs.
        THEN self.jobs.get(self.legacy).folder_id equals self.first and
          (legacy.unchanged, legacy.no_text, legacy.skipped) equals (1, 1, 1).
        """
        self.assertEqual(self.jobs.get(self.legacy).folder_id,self.first)
        legacy=self.jobs.get(self.legacy)
        self.assertEqual((legacy.unchanged,legacy.no_text,legacy.skipped),(1,1,1))
        def start():
            scope=CrawlScope(roots=['/A'],glob_patterns=['*'],folders=[CrawlFolder('/A',folder_id=self.first)])
            try: return self.jobs.create(scope,force_reindex=True,folder_id=self.first)
            except psycopg.errors.UniqueViolation: return None
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _:start(),range(2)))
        self.assertEqual(sum(job is not None for job in results),1)
        first=next(job for job in results if job)
        second=self.jobs.create(CrawlScope(roots=['/B'],glob_patterns=['*']),force_reindex=False,folder_id=self.second)
        with psycopg.connect(self.url) as c:
            c.execute('UPDATE indexing.bulk_index_jobs SET indexed_count=7,completed_count=7,upsert_count=10,discovered_count=10 WHERE id=%s',(first.job_id,))
            c.execute('UPDATE indexing.bulk_index_jobs SET indexed_count=3,completed_count=3,upsert_count=5,discovered_count=5 WHERE id=%s',(second.job_id,))
        self.jobs.cancel(first.job_id)
        self.assertEqual(self.jobs.get(second.job_id).status,'queued')
        overview=self.jobs.overview()
        self.assertEqual(overview['totals']['indexed'],10)
        self.assertEqual(overview['totals']['queued'],15)
        self.assertEqual(len(overview['folders']),2)
        self.assertEqual(overview['folders'][0]['job']['status'],'cancelled')
        with psycopg.connect(self.url) as c:
            c.execute('UPDATE crawl.folders SET is_active=false WHERE id=%s',(self.first,))
        self.assertEqual(self.jobs.overview()['totals']['indexed'],10)
        self.jobs.clear_completed_counters()
        cleared=BulkIndexJobService(self.url).overview()
        self.assertEqual(cleared['totals']['indexed'],3)
        self.assertIsNone(cleared['folders'][0]['job'])
        self.assertTrue(cleared['folders'][0]['counters_cleared'])
        self.assertEqual(self.jobs.get(first.job_id).indexed,7)
        self.assertEqual(self.jobs.get(second.job_id).status,'queued')
        self.assertEqual(self.jobs.clear_completed_counters()['cleared'],0)
        self.jobs.resume(first.job_id)
        self.assertEqual(self.jobs.overview()['totals']['indexed'],10)
        self.jobs.cancel(first.job_id)
        self.jobs.clear_completed_counters()
        replacement=start()
        self.assertEqual(self.jobs.overview()['totals']['indexed'],3)
        with self.assertRaises(psycopg.errors.UniqueViolation): self.jobs.resume(first.job_id)

    def test_result_categories_and_duplicate_receipts(self):
        """
        GIVEN the folder jobs PostgreSQL case configured with job.
        WHEN c.execute() runs.
        THEN the expected value equals (3, 1, 1, 1) and (overview['no_text'],
          overview['skipped']) equals (1, 1).
        """
        folder,scan=uuid4(),uuid4()
        with psycopg.connect(self.url) as c:
            c.execute("INSERT INTO crawl.folders VALUES(%s,'Results',true,%s)",(folder,self.source))
        job=self.jobs.create(CrawlScope(roots=['/Results'],glob_patterns=['*']),force_reindex=True,folder_id=folder)
        with psycopg.connect(self.url) as c:
            c.execute("UPDATE indexing.bulk_index_jobs SET status='running',scan_id=%s,upsert_count=3 WHERE id=%s",(scan,job.job_id))
        for result in ({'status':'unchanged'},{'status':'skipped','reason':'no_text'},{'status':'skipped'}):
            event=dict(message_id=str(uuid4()),bulk_job_id=str(job.job_id),bulk_scan_id=str(scan),file_path='/Results/file',operation='update')
            self.jobs.record_message_result(event,result)
            self.jobs.record_message_result(event,result)
        actual=self.jobs.get(job.job_id)
        self.assertEqual((actual.completed,actual.unchanged,actual.no_text,actual.skipped),(3,1,1,1))
        overview=next(f['job'] for f in self.jobs.overview()['folders'] if f['folder_id']==str(folder))
        self.assertEqual((overview['no_text'],overview['skipped']),(1,1))

    def test_sync_schedule_claims_misses_failures_and_removal(self):
        """
        GIVEN the folder jobs PostgreSQL case configured with folder.
        WHEN SyncScheduleService(self.url).get() runs.
        THEN SyncScheduleService(self.url).get(folder)['enabled'] is true and
          shown['summary'] equals 'Every 1 minute - UTC'.
        """
        from datetime import datetime,timedelta,timezone
        from unittest.mock import Mock
        from app.services.sync_schedule_service import SyncScheduleService
        from app.services.index_start_service import IndexStartError
        from shared.sync_schedule import SyncSchedule
        folder=uuid4()
        with psycopg.connect(self.url) as c:
            c.execute("INSERT INTO crawl.folders VALUES(%s,'Scheduled',true,%s)",(folder,self.source))
        service=SyncScheduleService(self.url)
        service.save(folder,SyncSchedule(kind='interval',interval_minutes=1))
        self.assertTrue(SyncScheduleService(self.url).get(folder)['enabled'])
        shown=next(f['schedule'] for f in self.jobs.overview()['folders'] if f['folder_id']==str(folder))
        self.assertEqual(shown['summary'],'Every 1 minute - UTC')
        self.assertTrue(shown['next_run_at'].endswith('+00:00'))
        now=datetime.now(timezone.utc)
        def due(seconds=10):
            with psycopg.connect(self.url) as c:
                c.execute('UPDATE indexing.sync_schedules SET next_run_at=%s WHERE folder_id=%s',(now-timedelta(seconds=seconds),folder))
        due()
        start=Mock()
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _:service.tick(start=start,now=now),range(2)))
        self.assertEqual(results.count(True),1)
        start.assert_called_once_with(folder)
        self.assertGreater(service.get(folder)['next_run_at'],now)
        due(3600)
        start.reset_mock()
        service.tick(start=start,now=now)
        start.assert_not_called()
        self.assertEqual(service.get(folder)['last_result'],'Skipped missed occurrence')
        due()
        service.tick(start=Mock(side_effect=IndexStartError('Folder already active')),now=now)
        self.assertEqual(service.get(folder)['last_result'],'Skipped')
        due()
        with self.assertLogs('app.services.sync_schedule_service',level='ERROR'):
            service.tick(start=Mock(side_effect=IndexStartError('Broker unavailable',503)),now=now)
        self.assertEqual(service.get(folder)['last_error'],'Broker unavailable')
        service.save(folder,SyncSchedule(enabled=False))
        due()
        self.assertFalse(service.tick(start=start,now=now))
        service.delete(folder)
        self.assertEqual(service.get(folder),{})
        service.save(folder,SyncSchedule())
        with psycopg.connect(self.url) as c:
            c.execute('DELETE FROM crawl.folders WHERE id=%s',(folder,))
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.sync_schedules WHERE folder_id=%s',(folder,)).fetchone()[0],0)

    def test_retry_state_policy_persistence_and_override(self):
        """
        GIVEN the folder jobs PostgreSQL case configured with folder.
        WHEN c.execute() runs.
        THEN identity.evaluate(dict(fresh))['status'] equals 'deferred' and the expected
          value equals failed_at.
        """
        from app.services.persistence_service import PersistenceService
        from app.services.file_identity_service import FileIdentityService
        from tempfile import TemporaryDirectory
        folder=uuid4()
        with psycopg.connect(self.url) as c:
            c.execute("INSERT INTO crawl.folders VALUES(%s,'Retries',true,%s,'manual',24)",(folder,self.source))
        persistence=PersistenceService(self.url)
        with TemporaryDirectory() as directory:
            path=Path(directory)/'retry.txt'
            path.write_text('failed attempt')
            first=dict(file_path=str(path),folder_id=str(folder),message_id=str(uuid4()),
                source_modified_ns=path.stat().st_mtime_ns,source_size_bytes=path.stat().st_size)
            persistence.record_retry_failure(first)
            fresh={**first,'message_id':str(uuid4())}
            identity=FileIdentityService(persistence)
            self.assertEqual(identity.evaluate(dict(fresh))['status'],'deferred')
            failed_at=persistence.get_retry_state(str(path),folder)['retry_after']
            self.assertEqual(identity.evaluate(dict(fresh))['status'],'deferred')
            self.assertEqual(persistence.get_retry_state(str(path),folder)['retry_after'],failed_at)
            self.assertEqual(identity.evaluate({**fresh,'retry_incomplete':True})['status'],'process')
            with psycopg.connect(self.url) as c:
                c.execute("UPDATE crawl.folders SET sync_retry_policy='cooldown',sync_retry_hours=1 WHERE id=%s",(folder,))
                c.execute("UPDATE indexing.file_retry_state SET failed_at=now()-interval '2 hours' WHERE file_path=%s",(str(path),))
            self.assertEqual(identity.evaluate(dict(fresh))['status'],'process')
            persistence.clear_retry_failure(str(path))
            self.assertIsNone(persistence.get_retry_state(str(path),folder))
        job=self.jobs.create(CrawlScope(roots=['/Retries'],glob_patterns=['*']),force_reindex=False,folder_id=folder,retry_incomplete=True)
        self.assertTrue(self.jobs.get(job.job_id).retry_incomplete)
        self.assertEqual(self.jobs.get(job.job_id).mode,'update')

    def test_z_remove_retired_local_source(self):
        """
        GIVEN the folder jobs PostgreSQL case configured with job.
        WHEN c.execute() runs.
        THEN fetchone() is absent and the expected value is absent.
        """
        source,folder,document=uuid4(),uuid4(),uuid4()
        with psycopg.connect(self.url) as c:
            c.execute("ALTER TABLE crawl.storage_sources ADD COLUMN source_type text NOT NULL DEFAULT 'native_agent'")
            c.execute('ALTER TABLE crawl.folders ADD FOREIGN KEY(source_id) REFERENCES crawl.storage_sources(id) ON DELETE RESTRICT')
            c.execute("INSERT INTO crawl.storage_sources VALUES(%s,'Local files',false,'local_bind')",(source,))
            c.execute("INSERT INTO crawl.folders VALUES(%s,'/local',false,%s)",(folder,source))
            c.execute("INSERT INTO indexing.documents(id,folder_id,file_path,file_name) VALUES(%s,%s,'/local/file.txt','file.txt')",(document,folder))
            c.execute("INSERT INTO indexing.document_chunks(document_id,chunk_index,chunk_text) VALUES(%s,0,'Keep indexed text')",(document,))
        job=self.jobs.create(CrawlScope(roots=['/local'],glob_patterns=['*']),force_reindex=False,folder_id=folder)
        with psycopg.connect(self.url) as c:
            migration=Path('deployment/sql/migrations/crawl/010_remove_local_bind_sources.sql').read_text().split('-- migrate:down')[0]
            c.execute(migration)
            c.execute(migration)
            self.assertIsNone(c.execute('SELECT id FROM crawl.storage_sources WHERE id=%s',(source,)).fetchone())
            self.assertIsNone(c.execute('SELECT id FROM crawl.folders WHERE id=%s',(folder,)).fetchone())
            self.assertIsNone(c.execute('SELECT folder_id FROM indexing.documents WHERE id=%s',(document,)).fetchone()[0])
            self.assertEqual(c.execute('SELECT chunk_text FROM indexing.document_chunks WHERE document_id=%s',(document,)).fetchone()[0],'Keep indexed text')
            self.assertIsNotNone(c.execute('SELECT id FROM crawl.storage_sources WHERE id=%s',(self.source,)).fetchone())
        self.assertIsNone(self.jobs.get(job.job_id).folder_id)
        self.assertNotIn(str(folder),[f['folder_id'] for f in self.jobs.overview()['folders']])
