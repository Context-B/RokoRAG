"""Real PostgreSQL reconciliation with a controlled Native file inventory."""
import pytest
import asyncio
import os
import unittest
from unittest.mock import patch, Mock, AsyncMock
from uuid import uuid4

import psycopg
from app.dataservices.crawl_scope_service import CrawlFolder,CrawlScope
from app.services.bulk_index_job_service import BulkIndexJobService
from app.services.corpus_reconciliation import run_corpus_scan,CorpusReconciliation
from app.services.embedding_rebuild_service import EmbeddingRebuildService
from app.services.native_file_service import source_path
from app.services.scan_consumer import ScanCancelled
from tests import test_index_versions as schema_tests
from tests.test_index_versions import profile


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get('INDEX_VERSION_TEST_DATABASE_URL'),'isolated PostgreSQL required')
class CorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url=os.environ['INDEX_VERSION_TEST_DATABASE_URL']
        schema_tests.IndexVersionDatabaseTests.create_schema.__func__(cls)

    def setUp(self):
        self.source,self.folder=uuid4(),uuid4()
        self.root=source_path(str(self.source),'Pictures/Screenshots')
        self.scope=CrawlScope(roots=[self.root],glob_patterns=['*'],folders=[CrawlFolder(
            root_path=self.root,source_root=source_path(str(self.source)),source_type='native_agent',
            source_id=self.source,relative_path='Pictures/Screenshots',folder_id=self.folder)])
        with psycopg.connect(self.url) as c:
            c.execute('TRUNCATE indexing.embedding_rebuild_jobs,indexing.bulk_index_jobs,indexing.index_versions,indexing.documents,crawl.folders CASCADE')
            c.execute('INSERT INTO crawl.folders(id,folder_path) VALUES (%s,%s)',(self.folder,self.root))
        self.present=set()
        self.discovered=[]
        self.jobs=BulkIndexJobService(self.url)
        self.rebuild=EmbeddingRebuildService(self.url)
        self.install('app.dataservices.crawl_scope_service.CrawlScopeService.get_scope',return_value=self.scope)
        self.inspect=self.install('app.services.native_file_service.NativeFileService.inspect',return_value={'generation':'1:vol:root:time:0','identity':'vol:folder:time:0'})
        self.exists=self.install('app.services.native_file_service.NativeFileService.is_file',side_effect=lambda p, **kwargs:p in self.present)
        self.install('app.services.embedding_rebuild_service.resolve_preparation',side_effect=lambda p:p)
        self.install('app.services.embedding_rebuild_service.validate_profile',side_effect=lambda p:p)
        self.install('app.services.index_version_service.validate_profile',side_effect=lambda p:p)
        self.install('app.services.search_service.query_vector',return_value=[1.,0.])
        self.install('app.services.embedding_rebuild_service.prepare_chunks',side_effect=lambda source,*args:source)
        self.install('app.services.embedding_rebuild_service.embed_with_overflow_recovery',side_effect=lambda texts,fn:((t,[1.,0.]) for t in texts))
        self.install('app.services.pipeline_steps._normalize_file_change',side_effect=lambda e:{**e,'source_modified_ns':1,'source_size_bytes':4})
        self.install('app.services.file_identity_service.FileIdentityService.calculate',return_value=Mock(file_hash='hash',file_size=4,mime_type='text/plain'))
        self.parse=self.install('app.services.pipeline_steps._iter_parsed_chunks',side_effect=lambda *a:iter(['text']))
        self.install('app.services.embedding_rebuild_service.EmbeddingRebuildService.publish_deferred',return_value=False)
        self.install('app.services.corpus_reconciliation.scan_files',side_effect=self.scan)

    def install(self,name,**kwargs):
        p=patch(name,**kwargs);m=p.start();self.addCleanup(p.stop);return m

    def seed(self,name,*,indexed=False):
        path=self.root+'/'+name
        with psycopg.connect(self.url) as c:
            identifier=c.execute("INSERT INTO indexing.documents(file_path,file_name,folder_id,status) VALUES (%s,%s,%s,%s) RETURNING id",
                (path,name,self.folder,'indexed' if indexed else 'pending')).fetchone()[0]
        return path,identifier

    async def scan(self,request,cursor):
        for n,path in enumerate(self.discovered):
            if cursor and n<=int(cursor['relative_path']): continue
            yield {'root_index':0,'relative_path':str(n)},path,str(self.folder)

    def sync(self,source=None,publisher=None):
        job=self.jobs.create(self.scope,force_reindex=False)
        request=self.jobs.prepare_scan(job.job_id)
        asyncio.run(run_corpus_scan(request,self.url,source=source or self.scan,publisher=publisher or AsyncMock()))
        return job,request

    def test_full_discovers_new_preserves_existing_and_removes_unindexed_leftover(self):
        """
        GIVEN the corpus reconciliation case configured with new and job.
        WHEN c.execute() runs.
        THEN full discovers new preserves existing and removes unindexed leftover.
        """
        old,old_id=self.seed('file.jpg',indexed=True)
        keep,keep_id=self.seed('screenshots/file.jpg',indexed=True)
        new=self.root+'/new.txt'
        self.present={keep,new};self.discovered=[keep,new]
        job=self.rebuild.schedule(profile(),operation='full')
        self.assertEqual(job['total_count'],0)
        self.rebuild.work_once()  # scan/reconcile; never publish ordinary updates
        state=self.rebuild.latest()
        self.assertEqual((state['total_count'],state['deleted_count']),(3,1))
        with psycopg.connect(self.url) as c:
            docs=dict(c.execute('SELECT file_path,id FROM indexing.documents').fetchall())
        self.assertNotIn(old,docs);self.assertEqual(docs[keep],keep_id);self.assertIn(new,docs)
        for _ in range(3): self.rebuild.work_once()
        self.assertTrue(self.rebuild.latest()['activated']);self.assertEqual(self.parse.call_count,2)
        with psycopg.connect(self.url) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.index_documents').fetchone()[0],2)

    def test_sync_deletes_before_publishing_and_uses_change_detection(self):
        """
        GIVEN the corpus reconciliation fixtures used by this case.
        WHEN c.execute() runs.
        THEN sync deletes before publishing and uses change detection.
        """
        gone,_=self.seed('gone.txt');keep,identifier=self.seed('keep.txt',indexed=True)
        self.present={keep};self.discovered=[keep,self.root+'/new.txt']
        async def accepted(event):
            with psycopg.connect(self.url) as c:
                self.assertEqual(c.execute('SELECT count(*) FROM indexing.documents WHERE file_path=%s',(gone,)).fetchone()[0],0)
            self.assertFalse(event['force_reindex'])
        publisher=AsyncMock();publisher.file.side_effect=accepted
        job,_=self.sync(publisher=publisher)
        state=self.jobs.get(job.job_id)
        self.assertEqual((state.discovered,state.deleted,state.queued,state.phase),(2,1,3,'indexing'))
        self.assertEqual(publisher.file.await_count,2)

    def test_submitted_count_is_visible_before_finalization(self):
        """GIVEN a confirmed batch WHEN finalization has yet to run THEN the operator already sees its submitted count."""
        self.discovered = [self.root + '/a.txt', self.root + '/b.txt']
        finish = CorpusReconciliation.finish
        def finish_while_file_is_busy(scan):
            """Read the visible checkpoint and finalize with another connection holding a shared corpus lock."""
            from app.services.index_version_service import INDEXING_GATE
            state = self.jobs.get(scan.job_id)
            self.assertEqual((state.phase, state.queued), ('publishing', 2))
            with psycopg.connect(self.url) as worker:
                worker.execute('SELECT pg_advisory_xact_lock_shared(%s)', (INDEXING_GATE,))
                finish(scan)

        # A lock regression must fail this test rather than deadlocking the runner.
        with patch.dict(os.environ, PGOPTIONS='-c lock_timeout=3000'), patch.object(CorpusReconciliation, 'finish', finish_while_file_is_busy):
            job, _ = self.sync()
        self.assertEqual(self.jobs.get(job.job_id).phase, 'indexing')

    def test_incomplete_scan_cannot_delete_or_publish_and_can_resume(self):
        """
        GIVEN the corpus reconciliation case configured with job and req.
        WHEN asyncio.run() runs.
        THEN incomplete scan cannot delete or publish and can resume.
        """
        gone,_=self.seed('gone.txt')
        self.discovered=[self.root+f'/{i}.txt' for i in range(105)]
        async def broken(request,cursor):
            async for row in self.scan(request,cursor): yield row
            raise TimeoutError('scan interrupted')
        job=self.jobs.create(self.scope,force_reindex=False);req=self.jobs.prepare_scan(job.job_id)
        publisher=AsyncMock()
        with self.assertRaises(TimeoutError): asyncio.run(run_corpus_scan(req,self.url,source=broken,publisher=publisher))
        publisher.file.assert_not_called()
        with psycopg.connect(self.url) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.documents').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.corpus_scan_files').fetchone()[0],100)
        asyncio.run(run_corpus_scan(req,self.url,source=self.scan,publisher=publisher))
        self.assertEqual(publisher.file.await_count,105)
        self.assertEqual(self.jobs.get(job.job_id).deleted,1)

    def test_unavailable_candidate_is_preserved_and_full_switch_is_blocked(self):
        """
        GIVEN the corpus reconciliation case configured with job.
        WHEN self.rebuild.latest() runs.
        THEN unavailable candidate is preserved and full switch is blocked.
        """
        old,_=self.seed('old.txt')
        self.exists.side_effect=TimeoutError('offline')
        job=self.rebuild.schedule(profile(),operation='full');self.rebuild.work_once()
        self.assertEqual(self.rebuild.latest()['status'],'paused')
        self.assertFalse(self.rebuild.latest()['activated'])
        with psycopg.connect(self.url) as c: self.assertEqual(c.execute('SELECT count(*) FROM indexing.documents').fetchone()[0],1)
        self.exists.side_effect=lambda p, **kwargs:False
        self.rebuild.resume(job['id']);self.rebuild.work_once();self.rebuild.work_once()
        self.assertTrue(self.rebuild.latest()['activated'])

    def test_existing_unseen_excluded_and_outside_files_are_retained(self):
        """
        GIVEN the corpus reconciliation fixtures used by this case.
        WHEN self.jobs.get() runs.
        THEN existing unseen excluded and outside files are retained.
        """
        excluded,_=self.seed('excluded.txt')
        self.present={excluded}
        with psycopg.connect(self.url) as c:
            c.execute("INSERT INTO indexing.documents(file_path,file_name,folder_id) VALUES ('/outside/file.txt','file.txt',%s)",(self.folder,))
        job,_=self.sync()
        self.assertEqual(self.jobs.get(job.job_id).deleted,0)
        with psycopg.connect(self.url) as c: self.assertEqual(c.execute('SELECT count(*) FROM indexing.documents').fetchone()[0],2)

    def test_recreated_file_is_preserved_at_reverse_check(self):
        """
        GIVEN the corpus reconciliation fixtures used by this case.
        WHEN self.jobs.get() runs.
        THEN recreated file is preserved at reverse check.
        """
        path,_=self.seed('recreated.txt')
        async def empty(request,cursor):
            self.present.add(path)
            if False: yield None
        job,_=self.sync(source=empty)
        self.assertEqual(self.jobs.get(job.job_id).deleted,0)

    def test_identity_change_blocks_resume_and_deletion(self):
        """
        GIVEN the corpus reconciliation case configured with job and req.
        WHEN service.validate() runs.
        THEN identity change blocks resume and deletion.
        """
        path,_=self.seed('gone.txt')
        job=self.jobs.create(self.scope,force_reindex=False);req=self.jobs.prepare_scan(job.job_id)
        service=CorpusReconciliation(req,self.url);service.validate()
        self.inspect.return_value={'generation':'2:vol:other:time:0','identity':'vol:folder:time:0'}
        with self.assertRaisesRegex(ValueError,'identity changed'):
            asyncio.run(run_corpus_scan(req,self.url,source=self.scan,publisher=AsyncMock()))
        with psycopg.connect(self.url) as c: self.assertEqual(c.execute('SELECT count(*) FROM indexing.documents').fetchone()[0],1)

    def test_cancelled_scan_cannot_reconcile(self):
        """
        GIVEN the corpus reconciliation fixtures used by this case.
        WHEN self.jobs.prepare_scan() runs.
        THEN cancelled scan cannot reconcile.
        """
        self.seed('gone.txt')
        job=self.jobs.create(self.scope,force_reindex=False);req=self.jobs.prepare_scan(job.job_id)
        self.jobs.cancel(job.job_id)
        with self.assertRaises(ScanCancelled):
            asyncio.run(run_corpus_scan(req,self.url,source=self.scan,publisher=AsyncMock()))

    def test_failed_publication_replays_stable_ids_and_receipts_once(self):
        """
        GIVEN the corpus reconciliation case configured with job and req.
        WHEN asyncio.run() runs.
        THEN ConnectionError is raised and messages[0]['message_id'] equals
          messages[1]['message_id'].
        """
        from uuid import UUID
        self.discovered=[self.root+'/new.txt'];self.present=set(self.discovered)
        job=self.jobs.create(self.scope,force_reindex=False);req=self.jobs.prepare_scan(job.job_id)
        messages=[]
        async def lose_confirmation(event):
            messages.append(event)
            self.jobs.record_message_result(event,{'status':'indexed'})
            raise ConnectionError('confirmation lost')
        publisher=AsyncMock();publisher.file.side_effect=lose_confirmation
        with self.assertRaises(ConnectionError):
            asyncio.run(run_corpus_scan(req,self.url,source=self.scan,publisher=publisher))
        async def confirm(event):
            messages.append(event);self.jobs.record_message_result(event,{'status':'indexed'})
        publisher.file.side_effect=confirm
        asyncio.run(run_corpus_scan(req,self.url,source=self.scan,publisher=publisher))
        self.assertEqual(messages[0]['message_id'],messages[1]['message_id'])
        self.assertEqual(self.jobs.get(job.job_id).completed,1)
        self.assertEqual(self.jobs.get(job.job_id).status,'completed')

    def test_configuration_change_requires_fresh_scan(self):
        """
        GIVEN the corpus reconciliation case configured with job and req.
        WHEN service.validate() runs.
        THEN configuration change requires fresh scan.
        """
        job=self.jobs.create(self.scope,force_reindex=False);req=self.jobs.prepare_scan(job.job_id)
        service=CorpusReconciliation(req,self.url);service.validate()
        from dataclasses import replace
        self.scope.folders=[replace(self.scope.folders[0],include_patterns=('*.pdf',))]
        with self.assertRaisesRegex(ValueError,'configuration changed'):
            asyncio.run(run_corpus_scan(req,self.url,source=self.scan,publisher=AsyncMock()))

    def test_full_cannot_activate_without_discovery(self):
        """
        GIVEN the corpus reconciliation case configured with job.
        WHEN self.rebuild._activate() runs.
        THEN full cannot activate without discovery.
        """
        job=self.rebuild.schedule(profile(),operation='full')
        with psycopg.connect(self.url) as conn:
            with self.assertRaisesRegex(RuntimeError,'corpus scan'):
                self.rebuild._activate(conn,job['id'],profile())

    def test_missing_excluded_file_and_disabled_child_are_not_deleted(self):
        """
        GIVEN the corpus reconciliation fixtures used by this case.
        WHEN self.jobs.get() runs.
        THEN missing excluded file and disabled child are not deleted.
        """
        from dataclasses import replace
        excluded,_=self.seed('excluded.tmp')
        child,_=self.seed('child/file.txt')
        self.scope.folders=[replace(self.scope.folders[0],exclude_patterns=('*.tmp',)),
            replace(self.scope.folders[0],folder_id=uuid4(),root_path=self.root+'/child',
                    relative_path='Pictures/Screenshots/child',is_active=False)]
        job,_=self.sync()
        self.assertEqual(self.jobs.get(job.job_id).deleted,0)
        self.exists.assert_not_called()
