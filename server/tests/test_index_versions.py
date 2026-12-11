"""Test index lifecycle and profile migrations against a disposable PostgreSQL database.

The database fixture rebuilds schemas in the dedicated test database.
Failure policy tests run without database access.
"""
import pytest
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg

from app.services.embedding_rebuild_service import (
    EmbeddingRebuildService, MissingStoredText, WaitingForSource, failure_policy)
from app.services.index_version_service import IndexVersionService, write_chunk, finish_document, publish_file_generation


def profile(name='A'):
    return dict(route_type='cloud_bifrost', model_reference=name, vector_dimensions=2,
        embedding_batch_size=64, chunk_target_tokens=400, generation_preparation_id=name,
        preparation={'max_tokens':8192,'preparation_id':name,'model':name}, document_format='plain')


class FailurePolicyTests(unittest.TestCase):
    def test_native_presence_requires_explicit_missing_confirmation(self):
        """
        GIVEN the index versions case configured with path.
        WHEN EmbeddingRebuildService._file_exists() runs.
        THEN native presence requires explicit missing confirmation.
        """
        from app.services.native_file_service import source_path
        from app.services.native_storage_service import NativeStorageError
        path=source_path(str(uuid4()),'screenshots/file.jpg')
        with patch('app.services.native_file_service.NativeFileService.stat') as metadata:
            for value in ({}, {'exists':False}, {'exists':False,'confirmedMissing':'true'},
                          {'exists':True}, {'exists':'false'}):
                with self.subTest(value=value):
                    metadata.return_value=value
                    with self.assertRaises(WaitingForSource): EmbeddingRebuildService._file_exists(path)
            metadata.return_value={'exists':False,'confirmedMissing':True}
            self.assertFalse(EmbeddingRebuildService._file_exists(path))
            metadata.return_value={'exists':True,'directory':False}
            self.assertTrue(EmbeddingRebuildService._file_exists(path))
            for error in (NativeStorageError('denied',403), NativeStorageError('not found',404),
                          NativeStorageError('offline',503), TimeoutError('timeout')):
                metadata.side_effect=error
                with self.subTest(error=error), self.assertRaises(WaitingForSource):
                    EmbeddingRebuildService._file_exists(path)

    def test_missing_text_is_terminal_and_not_a_source_retry(self):
        """
        GIVEN the index versions fixtures used by this case.
        WHEN failure_policy() runs.
        THEN missing text is terminal and not a source retry.
        """
        self.assertEqual(failure_policy(MissingStoredText('missing'),1),('failed',False,None,'missing_text'))

    def test_source_backoff_is_bounded(self):
        """
        GIVEN the index versions fixtures used by this case.
        WHEN failure_policy() runs.
        THEN source backoff is bounded.
        """
        self.assertEqual(failure_policy(WaitingForSource('offline'),1)[2],60)
        self.assertEqual(failure_policy(WaitingForSource('offline'),100)[2],3600)

    def test_individual_retries_and_service_pause(self):
        """
        GIVEN the index versions fixtures used by this case.
        WHEN failure_policy() runs.
        THEN individual retries and service pause.
        """
        self.assertEqual(failure_policy(RuntimeError('document'),1)[:3],('pending',False,60))
        self.assertEqual(failure_policy(RuntimeError('document'),2)[:3],('pending',False,300))
        self.assertEqual(failure_policy(RuntimeError('document'),3)[0],'failed')
        self.assertTrue(failure_policy(TimeoutError(),1)[1])


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get('INDEX_VERSION_TEST_DATABASE_URL'), 'isolated PostgreSQL required')
class IndexVersionDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url=os.environ['INDEX_VERSION_TEST_DATABASE_URL']
        cls.create_schema()

    @classmethod
    def create_schema(cls, *, before=None):
        """Rebuild the disposable schemas, optionally stopping before one migration."""
        with psycopg.connect(cls.url) as c:
            if c.execute('SELECT current_database()').fetchone()[0]!='rokorag_index_test':
                raise RuntimeError('Refusing to reset a non-test database')
            c.execute('DROP SCHEMA IF EXISTS indexing CASCADE; DROP SCHEMA IF EXISTS ai CASCADE; DROP SCHEMA IF EXISTS crawl CASCADE')
            c.execute('CREATE EXTENSION IF NOT EXISTS vector')
            c.execute(Path('deployment/sql/migrations/crawl/001_app_schema.sql').read_text().split('-- migrate:down')[0])
            for folder in ('ai','indexing'):
                for path in sorted(Path('deployment/sql/migrations',folder).glob('*.sql')):
                    if path.name == before:
                        return
                    c.execute(path.read_text().split('-- migrate:down')[0])

    def setUp(self):
        self.service=EmbeddingRebuildService(self.url)
        self.versions=IndexVersionService(self.url)
        with psycopg.connect(self.url) as c:
            c.execute('TRUNCATE indexing.embedding_rebuild_jobs,indexing.index_versions,indexing.documents,crawl.folders CASCADE')
            c.execute('DELETE FROM ai.embedding_profiles')
            c.execute('UPDATE indexing.index_retention SET days=7,last_switch_at=NULL')
            self.folder=c.execute("INSERT INTO crawl.folders(folder_path) VALUES ('/fixture') RETURNING id").fetchone()[0]
            self.active=c.execute("INSERT INTO indexing.index_versions(role,profile,activated_at) VALUES ('active',%s::jsonb,now()) RETURNING id",(json.dumps(profile()),)).fetchone()[0]
        for name in ('app.services.embedding_rebuild_service.resolve_preparation',
                     'app.services.embedding_rebuild_service.validate_profile','app.services.index_version_service.validate_profile'):
            mock=patch(name,side_effect=lambda p:p);mock.start();self.addCleanup(mock.stop)
        deferred=patch.object(self.service,'publish_deferred',return_value=False);deferred.start();self.addCleanup(deferred.stop)
        query=patch('app.services.search_service.query_vector',return_value=[1.,0.]);query.start();self.addCleanup(query.stop)
        # Lifecycle fixtures have synthetic paths. Source reconciliation tests override this.
        exists=patch.object(self.service,'_file_exists',return_value=True);self.file_exists=exists.start();self.addCleanup(exists.stop)

    def seed(self,n=1):
        ids=[]
        with psycopg.connect(self.url) as c:
            for i in range(n):
                doc,gen=uuid4(),uuid4();ids.append(doc)
                c.execute("INSERT INTO indexing.documents(id,folder_id,file_path,file_name,status,embedding_generation_id) VALUES (%s,%s,%s,%s,'indexed',%s)",
                          (doc,self.folder,f'/fixture/{doc}',str(doc),gen))
                write_chunk(c,self.active,doc,gen,0,'original',[1.,0.]);finish_document(c,self.active,doc,gen)
        return ids

    def test_bifrost_upgrade_preserves_model_references_and_existing_vectors(self):
        """GIVEN legacy cloud profiles, index snapshots, and a paused rebuild.
        WHEN the BiFrost naming migration runs.
        THEN saved routes change and the same vector and rebuild IDs remain usable.
        """
        migration = Path('deployment/sql/migrations/indexing/039_bifrost_profile_names.sql')
        self.addCleanup(self.create_schema)
        self.create_schema(before=migration.name)
        legacy = {**profile(), 'route_type': 'cloud_litellm'}
        with psycopg.connect(self.url) as connection:
            self.folder = connection.execute(
                "INSERT INTO crawl.folders(folder_path) VALUES ('/fixture') RETURNING id").fetchone()[0]
            self.active = connection.execute(
                "INSERT INTO indexing.index_versions(role,profile) VALUES ('active',%s::jsonb) RETURNING id",
                (json.dumps(legacy),)).fetchone()[0]
            connection.execute(
                "INSERT INTO indexing.index_versions(role,profile) VALUES ('prior',%s::jsonb)",
                (json.dumps(legacy),))
            building = connection.execute(
                "INSERT INTO indexing.index_versions(role,profile) VALUES ('building',%s::jsonb) RETURNING id",
                (json.dumps(legacy),)).fetchone()[0]
            connection.execute(
                "INSERT INTO ai.embedding_profiles(profile_name,route_type,litellm_model_id,"
                "vector_dimensions,embedding_batch_size,is_default) "
                "VALUES ('default-cloud-litellm','cloud_litellm','A',2,64,true)")
            job_id = connection.execute(
                "INSERT INTO indexing.embedding_rebuild_jobs(index_id,target_profile,target_space,status,operation) "
                "VALUES (%s,%s::jsonb,'fixture-space','paused','reindex') RETURNING id",
                (building, json.dumps(legacy))).fetchone()[0]
        self.seed()
        with psycopg.connect(self.url) as connection:
            vector_query = "SELECT id, index_id, document_id, embedding::text, embedding_space FROM indexing.index_vectors"
            original_vectors = connection.execute(vector_query).fetchall()
            connection.execute(migration.read_text().split('-- migrate:down')[0])
            self.assertTrue(original_vectors)
            self.assertEqual(connection.execute(vector_query).fetchall(), original_vectors)
            self.assertEqual(connection.execute(
                "SELECT profile_name,route_type,bifrost_model_id FROM ai.embedding_profiles WHERE is_default"
            ).fetchone(), ('default-cloud-bifrost', 'cloud_bifrost', 'A'))
            snapshots = connection.execute("SELECT role, profile FROM indexing.index_versions").fetchall()
            self.assertEqual(dict(snapshots), dict.fromkeys(('active', 'prior', 'building'), profile()))
            self.assertEqual(connection.execute(
                "SELECT target_profile,target_space,status FROM indexing.embedding_rebuild_jobs WHERE id=%s",
                (job_id,)).fetchone(), (profile(), 'fixture-space', 'paused'))
            # Bring the fixture up to the schema used by the current service.
            for later in sorted(migration.parent.glob("*.sql")):
                if later.name > migration.name:
                    connection.execute(later.read_text().split("-- migrate:down")[0])
        resumed = self.service.resume(job_id)
        self.assertEqual((resumed['id'], resumed['status']), (str(job_id), 'running'))

    def complete(self,job,fail=0):
        if job['operation']=='full': self.freeze_full_inventory(job)
        with psycopg.connect(self.url) as c:
            items=c.execute('SELECT document_id,result_generation_id FROM indexing.embedding_rebuild_items WHERE job_id=%s ORDER BY document_id',(job['id'],)).fetchall()
            for i,(doc,gen) in enumerate(items):
                if i<fail:
                    c.execute("UPDATE indexing.embedding_rebuild_items SET status='failed',error_kind='document' WHERE job_id=%s AND document_id=%s",(job['id'],doc))
                else:
                    write_chunk(c,job['index_id'],doc,gen,0,'replacement',[0.,1.]);finish_document(c,job['index_id'],doc,gen)
                    c.execute("UPDATE indexing.embedding_rebuild_items SET status='completed' WHERE job_id=%s AND document_id=%s",(job['id'],doc))

    def freeze_full_inventory(self,job):
        # These lifecycle tests begin after discovery. Corpus tests exercise the
        # real scanner, reconciliation, and full-rebuild handoff independently.
        with psycopg.connect(self.url) as c:
            scan=uuid4()
            c.execute("INSERT INTO indexing.bulk_index_jobs(id,mode,status,roots,glob_patterns) VALUES (%s,'force','completed','[]','[]')",(scan,))
            c.execute('UPDATE indexing.embedding_rebuild_jobs SET scan_job_id=%s WHERE id=%s',(scan,job['id']))
            c.execute('INSERT INTO indexing.embedding_rebuild_items(job_id,document_id,source_generation_id) '
                'SELECT %s,id,embedding_generation_id FROM indexing.documents ON CONFLICT DO NOTHING',(job['id'],))

    def test_99_percent_switch_and_oldest_retention(self):
        """
        GIVEN the index versions case configured with job.
        WHEN self.versions.overview() runs.
        THEN prior['id'] equals self.active and prior['documents'] equals 100.
        """
        self.seed(100)
        job=self.service.schedule(profile('B'));self.complete(job,fail=1);self.service.work_once()
        state=self.versions.overview();prior=next(v for v in state['versions'] if v['role']=='prior')
        self.assertEqual(prior['id'],self.active);self.assertEqual(prior['documents'],100)
        self.assertTrue(self.service.latest()['activated'])
        first_expiry=prior['expires_at']
        job=self.service.schedule(profile('C'));self.complete(job);self.service.work_once()
        state=self.versions.overview();self.assertEqual(len(state['versions']),2)
        prior=next(v for v in state['versions'] if v['role']=='prior')
        self.assertEqual(prior['id'],self.active);self.assertGreater(prior['expires_at'],first_expiry)

    def test_same_model_operations_replace_in_active_index_without_prior(self):
        """
        GIVEN the index versions case configured with docs.
        WHEN c.execute() runs.
        THEN job['in_place'] is true and job['index_id'] equals self.active.
        """
        docs=self.seed(2)
        for operation in ('reindex','full'):
            job=self.service.schedule(profile(),operation=operation)
            self.assertTrue(job['in_place'])
            self.assertEqual(job['index_id'],self.active)
            self.complete(job,fail=1)
            self.service.work_once()
            state=self.service.latest()
            self.assertEqual((state['status'],state['failed_count']),('completed',1))
            self.assertEqual([(v['id'],v['role']) for v in self.versions.overview()['versions']],[(self.active,'active')])
            with psycopg.connect(self.url) as c:
                generations=c.execute('SELECT document_id,generation_id FROM indexing.index_documents ORDER BY document_id').fetchall()
                failed=c.execute("SELECT document_id FROM indexing.embedding_rebuild_items WHERE job_id=%s AND status='failed'",(job['id'],)).fetchone()[0]
                self.assertEqual(c.execute('SELECT count(*) FROM indexing.index_vectors WHERE index_id=%s',(self.active,)).fetchone()[0],2)
                self.assertIn(failed,docs)
                self.assertNotEqual(dict(generations)[failed],c.execute('SELECT result_generation_id FROM indexing.embedding_rebuild_items WHERE job_id=%s AND document_id=%s',(job['id'],failed)).fetchone()[0])
            self.service.resume(job['id'])
            with patch.object(self.service,'_source',side_effect=lambda *args:(t for t in ['replacement'])), \
                 patch('app.services.embedding_rebuild_service.prepare_chunks',side_effect=lambda source,*args:source), \
                 patch('app.services.embedding_rebuild_service.embed_with_overflow_recovery',side_effect=lambda texts,fn:((t,[0.,1.]) for t in texts)):
                self.service.work_once()
            self.assertEqual(self.service.latest()['failed_count'],0)

    def test_same_model_cancel_keeps_completed_document(self):
        """
        GIVEN the index versions case configured with job.
        WHEN c.execute() runs.
        THEN same model cancel keeps completed document.
        """
        self.seed()
        job=self.service.schedule(profile())
        self.complete(job)
        self.service.cancel(job['id'])
        with psycopg.connect(self.url) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM indexing.index_versions WHERE role='prior'").fetchone()[0],0)
            self.assertEqual(c.execute("SELECT t.chunk_text FROM indexing.index_vectors v JOIN indexing.index_text_chunks t ON (t.document_id,t.generation_id,t.chunk_index)=(v.document_id,v.generation_id,v.chunk_index) WHERE v.index_id=%s",(self.active,)).fetchone()[0],'replacement')

    def test_same_model_worker_publishes_one_document_at_a_time(self):
        """
        GIVEN the index versions fixtures used by this case.
        WHEN c.execute() runs.
        THEN sorted() equals ['original', 'replacement'] and
          self.service.latest()['status'] equals 'completed'.
        """
        self.seed(2)
        self.service.schedule(profile())
        with patch.object(self.service,'_source',side_effect=lambda *args:(t for t in ['replacement'])), \
             patch('app.services.embedding_rebuild_service.prepare_chunks',side_effect=lambda source,*args:source), \
             patch('app.services.embedding_rebuild_service.embed_with_overflow_recovery',side_effect=lambda texts,fn:((t,[0.,1.]) for t in texts)):
            self.service.work_once()
            with psycopg.connect(self.url) as c:
                texts=[row[0] for row in c.execute("SELECT t.chunk_text FROM indexing.index_vectors v JOIN indexing.index_text_chunks t ON (t.document_id,t.generation_id,t.chunk_index)=(v.document_id,v.generation_id,v.chunk_index) WHERE v.index_id=%s ORDER BY v.document_id",(self.active,)).fetchall()]
            self.assertEqual(sorted(texts),['original','replacement'])
            self.service.work_once()
        self.service.work_once()
        self.assertEqual(self.service.latest()['status'],'completed')
        self.assertEqual(len(self.versions.overview()['versions']),1)

    def test_same_model_unavailable_source_keeps_searchable_document(self):
        """
        GIVEN the index versions fixtures used by this case.
        WHEN self.service.latest() runs.
        THEN same model unavailable source keeps searchable document.
        """
        self.seed()
        self.service.schedule(profile())
        self.file_exists.side_effect=WaitingForSource('source unavailable')
        self.service.work_once()
        self.service.work_once()
        state=self.service.latest()
        self.assertEqual((state['status'],state['waiting_count']),('running',1))
        self.assertEqual([(v['role'],v['documents']) for v in self.versions.overview()['versions']],[('active',1)])

    def test_below_threshold_requires_explicit_switch(self):
        """
        GIVEN the index versions case configured with job.
        WHEN self.service.latest() runs.
        THEN below threshold requires explicit switch.
        """
        self.seed(100);job=self.service.schedule(profile('B'));self.complete(job,fail=2);self.service.work_once()
        self.assertEqual(self.service.latest()['status'],'review')
        self.service.activate_partial(job['id'])
        self.assertTrue(self.service.latest()['activated'])

    def test_activation_rate_limit_retries_after_delay(self):
        """
        GIVEN the index versions case configured with job.
        WHEN self.service.latest() runs.
        THEN activation rate limit retries after delay.
        """
        from urllib.error import HTTPError
        self.seed();job=self.service.schedule(profile('B'));self.complete(job)
        with patch('app.services.search_service.query_vector',side_effect=HTTPError('test',429,'rate limit',{'Retry-After':'120'},None)):
            self.service.work_once()
        self.assertEqual(self.service.latest()['status'],'paused')
        with psycopg.connect(self.url) as c:
            delay=c.execute('SELECT extract(epoch FROM retry_after-now()) FROM indexing.embedding_rebuild_jobs WHERE id=%s',(job['id'],)).fetchone()[0]
            self.assertGreater(delay,110)
            c.execute("UPDATE indexing.embedding_rebuild_jobs SET retry_after=now()-interval '1 second' WHERE id=%s",(job['id'],))
        self.service.work_once()
        self.assertTrue(self.service.latest()['activated'])

    def test_retained_prior_recovery_cannot_be_resumed(self):
        """
        GIVEN the index versions case configured with first.
        WHEN self.versions.delete_prior() runs.
        THEN retained prior recovery cannot be resumed.
        """
        self.seed();first=self.service.schedule(profile('B'));self.complete(first);self.service.work_once()
        # Remove A so the next switch retains B and its completed operation.
        self.versions.delete_prior(self.active)
        second=self.service.schedule(profile('C'));self.complete(second);self.service.work_once()
        with self.assertRaisesRegex(RuntimeError,'retained prior'):
            self.service.resume(first['id'])

    def test_missing_text_does_not_read_source_or_stop_other_documents(self):
        """
        GIVEN the index versions case configured with docs and job.
        WHEN c.execute() runs.
        THEN missing text does not read source or stop other documents.
        """
        docs=self.seed(2);job=self.service.schedule(profile('B'))
        with psycopg.connect(self.url) as c:
            # Simulate corruption without destroying the retained prior vector test fixture.
            c.execute('UPDATE indexing.embedding_rebuild_items SET source_generation_id=%s WHERE job_id=%s AND document_id=%s',(uuid4(),job['id'],docs[0]))
        with patch('app.services.pipeline_steps._normalize_file_change',side_effect=AssertionError('source access')):
            # Isolate embeddings while exercising the real source lookup and persistence.
            with patch('app.services.embedding_rebuild_service.prepare_chunks',side_effect=lambda chunks,*args:chunks), \
                 patch('app.services.embedding_rebuild_service.embed_with_overflow_recovery',side_effect=lambda texts,fn:((t,[0.,1.]) for t in texts)):
                self.service.work_once();self.service.work_once();self.service.work_once()
        result=self.service.latest()
        self.assertEqual((result['completed_count'],result['failed_count'],result['status']),(1,1,'review'))
        self.assertEqual(result['errors'][0]['kind'],'missing_text')

    def test_waiting_source_blocks_99_percent_and_manual_switch_until_recovery(self):
        """
        GIVEN the index versions case configured with job.
        WHEN c.execute() runs.
        THEN waiting source blocks 99 percent and manual switch until recovery.
        """
        self.seed(100);job=self.service.schedule(profile('B'),operation='full');self.complete(job,fail=1)
        with psycopg.connect(self.url) as c:
            c.execute("UPDATE indexing.embedding_rebuild_items SET status='waiting',retry_after=now()+interval '1 hour' WHERE job_id=%s AND status='failed'",(job['id'],))
        self.service.work_once();self.assertFalse(self.service.latest()['activated'])
        with self.assertRaisesRegex(RuntimeError,'unfinished retries'):
            self.service.activate_partial(job['id'])
        self.service.resume(job['id'])
        with patch.object(self.service,'_source',return_value=iter(['returned text'])), \
             patch('app.services.embedding_rebuild_service.prepare_chunks',side_effect=lambda chunks,*args:chunks), \
             patch('app.services.embedding_rebuild_service.embed_with_overflow_recovery',side_effect=lambda texts,fn:((t,[0.,1.]) for t in texts)):
            # Real _source returns a generator with close().
            with patch.object(self.service,'_source',side_effect=lambda *args:(t for t in ['returned text'])):
                self.service.work_once()
        self.assertEqual(self.service.latest()['completed_count'],100)
        self.service.work_once();self.assertTrue(self.service.latest()['activated'])

    def test_confirmed_missing_is_deleted_from_all_versions_without_embedding(self):
        """
        GIVEN the index versions case configured with job and replacement.
        WHEN c.execute() runs.
        THEN confirmed missing is deleted from all versions without embedding.
        """
        missing, surviving = self.seed(2)
        job=self.service.schedule(profile('B')); self.complete(job); self.service.work_once()
        replacement=self.service.schedule(profile('C'))
        self.file_exists.side_effect=lambda path, limit: str(missing) not in path
        with psycopg.connect(self.url) as c:
            c.execute("INSERT INTO indexing.embedding_rebuild_deferred(file_path,event) VALUES (%s,'{}')",
                      (f'/fixture/{missing}',))
        with patch('app.services.embedding_rebuild_service.prepare_chunks',side_effect=lambda chunks,*args:chunks), \
             patch('app.services.embedding_rebuild_service.embed_with_overflow_recovery',side_effect=lambda texts,fn:((t,[0.,1.]) for t in texts)) as embed:
            self.service.work_once();self.service.work_once();self.service.work_once()
            self.assertEqual(embed.call_count,1)
        latest=self.service.latest()
        self.assertEqual((latest['deleted_count'],latest['total_count'],latest['completed_count']),(1,2,1))
        self.assertTrue(latest['activated'])
        with psycopg.connect(self.url) as c:
            for table in ('documents','index_text_chunks','index_vectors','index_documents','embedding_rebuild_items'):
                column='id' if table=='documents' else 'document_id'
                self.assertEqual(c.execute(f'SELECT count(*) FROM indexing.{table} WHERE {column}=%s',(missing,)).fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.embedding_rebuild_deferred').fetchone()[0],0)
        self.versions.restore(self.active)
        self.assertEqual(self.versions.overview()['versions'][0]['documents'],1)

    def test_size_policy_removes_document_from_rebuild_without_retry(self):
        """GIVEN a searchable document WHEN a rebuild observes oversized metadata THEN all versions drop it and the job counts a skip."""
        from shared.file_size_policy import FileTooLarge
        self.seed()
        self.service.schedule(profile('B'))
        self.file_exists.side_effect = FileTooLarge(150_000_000, 100_000_000)
        with patch.object(self.service, '_source', side_effect=AssertionError('read oversized source')):
            self.service.work_once()
            self.service.work_once()
        result = self.service.latest()
        self.assertEqual((result['size_skipped_count'], result['failed_count'], result['total_count']), (1, 0, 1))
        self.assertIn('150 MB', result['last_size_skip'])
        self.assertTrue(all(version['documents'] == 0 for version in self.versions.overview()['versions']))

    def test_all_missing_finishes_empty_and_does_not_double_count(self):
        """
        GIVEN the index versions case configured with job.
        WHEN self.service.latest() runs.
        THEN all missing finishes empty and does not double count.
        """
        self.seed(2);job=self.service.schedule(profile('B'),operation='full');self.freeze_full_inventory(job)
        self.file_exists.return_value=False
        with patch.object(self.service,'_source',side_effect=AssertionError('must not read or embed missing files')):
            for _ in range(4): self.service.work_once()
        state=self.service.latest()
        self.assertEqual((state['deleted_count'],state['total_count'],state['completed_count']),(2,2,0))
        self.assertTrue(state['activated'])
        self.assertTrue(all(v['documents']==0 for v in self.versions.overview()['versions']))

    def test_existing_copies_keep_separate_ids(self):
        """
        GIVEN the index versions case configured with docs.
        WHEN c.execute() runs.
        THEN existing copies keep separate IDs.
        """
        docs=self.seed(2)
        with psycopg.connect(self.url) as c:
            c.execute("UPDATE indexing.documents SET file_name='same.jpg',file_hash='same-content' WHERE id=ANY(%s)",(docs,))
        self.service.schedule(profile('B'))
        with patch('app.services.embedding_rebuild_service.prepare_chunks',side_effect=lambda chunks,*args:chunks), \
             patch('app.services.embedding_rebuild_service.embed_with_overflow_recovery',side_effect=lambda texts,fn:((t,[0.,1.]) for t in texts)):
            for _ in range(3): self.service.work_once()
        with psycopg.connect(self.url) as c:
            active_docs=c.execute("SELECT m.document_id FROM indexing.index_documents m JOIN indexing.index_versions v ON v.id=m.index_id WHERE v.role='active'").fetchall()
        self.assertEqual({row[0] for row in active_docs},set(docs))
        self.assertEqual(self.service.latest()['deleted_count'],0)

    def test_deletion_rolls_back_with_counter_if_processing_is_interrupted(self):
        """
        GIVEN index versions with counter if processing is interrupted.
        WHEN self.service.latest() runs.
        THEN deletion rolls back with counter if processing is interrupted.
        """
        doc=self.seed()[0];job=self.service.schedule(profile('B'))
        self.file_exists.return_value=False
        process=self.service._process
        def interrupted(*args):
            process(*args)
            raise TimeoutError('interrupted after deletion')
        with patch.object(self.service,'_process',side_effect=interrupted): self.service.work_once()
        self.assertEqual(self.service.latest()['deleted_count'],0)
        with psycopg.connect(self.url) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.documents WHERE id=%s',(doc,)).fetchone()[0],1)
        self.service.resume(job['id']);self.service.work_once()
        self.assertEqual(self.service.latest()['deleted_count'],1)

    def test_source_check_failure_preserves_inventory_and_retries(self):
        """
        GIVEN the index versions case configured with job.
        WHEN self.service.latest() runs.
        THEN source check failure preserves inventory and retries.
        """
        self.seed();job=self.service.schedule(profile('B'))
        self.file_exists.side_effect=WaitingForSource('source unavailable')
        self.service.work_once();self.service.work_once()
        state=self.service.latest()
        self.assertEqual((state['waiting_count'],state['deleted_count']),(1,0))
        self.assertFalse(state['activated'])
        self.assertIn('source unavailable',state['errors'][0]['message'])
        self.assertEqual(next(v for v in self.versions.overview()['versions'] if v['role']=='active')['documents'],1)
        self.file_exists.side_effect=None;self.file_exists.return_value=False
        self.service.resume(job['id']);self.service.work_once();self.service.work_once()
        self.assertTrue(self.service.latest()['activated'])

    def test_replace_and_cancel_retain_source_text(self):
        """
        GIVEN the index versions case configured with first and second.
        WHEN c.execute() runs.
        THEN first['index_id'] differs from second['index_id'] and len() equals 1.
        """
        self.seed();first=self.service.schedule(profile('B'));self.complete(first)
        second=self.service.schedule(profile('C'),replace=True)
        self.assertNotEqual(first['index_id'],second['index_id'])
        self.service.cancel(second['id'])
        self.assertEqual(len(self.versions.overview()['versions']),1)
        with psycopg.connect(self.url) as c:
            self.assertGreater(c.execute('SELECT count(*) FROM indexing.index_text_chunks').fetchone()[0],1)

    def test_manual_delete_expiry_and_restore(self):
        """
        GIVEN the index versions case configured with job.
        WHEN self.versions.overview() runs.
        THEN len() equals 1 and self.versions.overview()['versions'][0]['id'] equals
          self.active.
        """
        self.seed();job=self.service.schedule(profile('B'));self.complete(job);self.service.work_once()
        with patch('app.services.search_service.query_vector',return_value=[1.,0.]):
            self.versions.restore(self.active)
        self.assertEqual(len(self.versions.overview()['versions']),1)
        self.assertEqual(self.versions.overview()['versions'][0]['id'],self.active)
        job=self.service.schedule(profile('C'));self.complete(job);self.service.work_once()
        self.versions.retention(1)
        self.versions.delete_prior(self.active)
        with psycopg.connect(self.url) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.index_versions').fetchone()[0],1)
            self.assertGreater(c.execute('SELECT count(*) FROM indexing.index_text_chunks').fetchone()[0],1)

    def test_confirmed_deletion_cascades_all_indexes(self):
        """
        GIVEN the index versions case configured with docs and job.
        WHEN c.execute() runs.
        THEN the expected value equals 0.
        """
        docs=self.seed();job=self.service.schedule(profile('B'));self.complete(job);self.service.work_once()
        with psycopg.connect(self.url) as c:
            c.execute('DELETE FROM indexing.documents WHERE id=%s',(docs[0],))
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.index_vectors').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.index_text_chunks').fetchone()[0],0)

    def test_capacity_unknown_and_verified_mount(self):
        """
        GIVEN the index versions fixtures used by this case.
        WHEN self.versions.estimate() runs.
        THEN self.versions.estimate(profile())['free_bytes'] is absent and
          self.versions.estimate(profile())['insufficient'] is true.
        """
        self.seed()
        with patch.dict(os.environ,{},clear=True):
            self.assertIsNone(self.versions.estimate(profile())['free_bytes'])
        with patch.dict(os.environ,{'POSTGRES_STORAGE_PROBE_PATH':'/verified-db'}), \
             patch('os.path.ismount',return_value=True),patch('shutil.disk_usage') as usage:
            usage.return_value.free=1
            self.assertTrue(self.versions.estimate(profile())['insufficient'])

    def test_failed_normal_file_update_retains_searchable_generation(self):
        """
        GIVEN the index versions case configured with doc and gen.
        WHEN c.execute() runs.
        THEN failed normal file update retains searchable generation.
        """
        from app.services.persistence_service import PersistenceService
        from shared.embedding_space import embedding_space
        doc=self.seed()[0]
        with psycopg.connect(self.url) as c:
            path=c.execute('SELECT file_path FROM indexing.documents WHERE id=%s',(doc,)).fetchone()[0]
            original=c.execute('SELECT generation_id FROM indexing.index_documents WHERE document_id=%s',(doc,)).fetchone()[0]
        service=PersistenceService(self.url);gen=uuid4()
        service.begin_embedding_generation(path,gen,1,self.folder)
        service.persist_generation_chunk(path,gen,0,'broken partial',[0.,1.],embedding_space(profile()))
        service.finish_generation({'event':{'file_path':path},'generation_id':str(gen),'chunk_count':2,'profile':profile()},interrupted=True)
        with psycopg.connect(self.url) as c:
            self.assertEqual(c.execute('SELECT generation_id FROM indexing.index_documents WHERE document_id=%s',(doc,)).fetchone()[0],original)
        service.begin_embedding_generation(path,gen,1,self.folder)
        service.finish_generation({'event':{'file_path':path},'generation_id':str(gen),'chunk_count':1,'profile':profile()})
        with psycopg.connect(self.url) as c:
            self.assertEqual(c.execute('SELECT generation_id FROM indexing.index_documents WHERE document_id=%s',(doc,)).fetchone()[0],gen)

    def test_search_snapshot_survives_switch_and_cleanup(self):
        """
        GIVEN the index versions case configured with job.
        WHEN SearchService().search_authorized() runs.
        THEN result['results'][0]['text'] equals 'original' and repo.chunks(doc, (0, 0),
          100)[0][3] equals 'replacement'.
        """
        from types import SimpleNamespace
        from unittest.mock import Mock
        from app.services.search_service import SearchService
        from app.schemas.search import SearchRequest
        from app.services.document_retrieval_service import DocumentRetrievalRepository
        self.seed();job=self.service.schedule(profile('B'));self.complete(job)
        auth=Mock(allow_all_documents=True);auth.authorize.return_value=[True]
        def switch_during_query(query,p):
            if query=='test':
                self.service.work_once()
                self.versions.delete_prior(self.active)
            return [1.,0.]
        with patch('app.services.search_service.settings',SimpleNamespace(database_url=self.url)), \
             patch('app.services.search_service.query_vector',side_effect=switch_during_query):
            result=SearchService().search_authorized(SearchRequest(query='test'),'token',auth)
        self.assertEqual(result['results'][0]['text'],'original')
        repo=DocumentRetrievalRepository(self.url)
        doc=repo.document(result['results'][0]['document_id'])
        self.assertEqual(repo.chunks(doc,(0,0),100)[0][3],'replacement')

    def test_expiry_removes_vectors_but_not_retry_text(self):
        """
        GIVEN the index versions case configured with job.
        WHEN c.execute() runs.
        THEN expiry removes vectors but not retry text.
        """
        self.seed();job=self.service.schedule(profile('B'));self.complete(job);self.service.work_once()
        with psycopg.connect(self.url) as c:
            c.execute("UPDATE indexing.index_versions SET expires_at=now()-interval '1 second' WHERE role='prior'")
        self.assertEqual(self.versions.cleanup(),1)
        with psycopg.connect(self.url) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.index_vectors').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.index_text_chunks').fetchone()[0],2)

    def test_full_rebuild_waits_for_source_without_losing_prior(self):
        """
        GIVEN the index versions case configured with job.
        WHEN self.service.latest() runs.
        THEN full rebuild waits for source without losing prior.
        """
        self.seed();job=self.service.schedule(profile('B'),operation='full');self.freeze_full_inventory(job)
        with patch('app.services.pipeline_steps._normalize_file_change',side_effect=FileNotFoundError('offline')):
            self.service.work_once()
        self.assertEqual(self.service.latest()['waiting_count'],1)
        self.assertEqual(next(v for v in self.versions.overview()['versions'] if v['role']=='active')['documents'],1)

    def test_service_pause_never_exhausts_document_or_switches(self):
        """
        GIVEN the index versions fixtures used by this case.
        WHEN self.service.latest() runs.
        THEN job['status'] equals 'paused' and job['failed_count'] equals 0.
        """
        self.seed();self.service.schedule(profile('B'))
        with patch.object(self.service,'_process',side_effect=TimeoutError('provider outage')):
            self.service.work_once()
        job=self.service.latest();self.assertEqual(job['status'],'paused');self.assertEqual(job['failed_count'],0)
        self.assertFalse(job['activated'])
        self.service.work_once();self.assertEqual(self.service.latest()['status'],'paused')


if __name__=='__main__':
    unittest.main()
