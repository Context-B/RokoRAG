"""Shared scan inventory and reverse reconciliation for Sync and full rebuild.

Inventory rows are observations, not a work queue. Only after reconciliation
does Sync publish executable work to RabbitMQ; full rebuild consumes the same
inventory into its existing replacement-index job.
"""
import asyncio
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.services.bulk_index_job_service import BulkIndexJobService
from app.services.index_version_service import INDEXING_GATE
from app.services.native_scan_stream import scan_files
from app.services.scan_consumer import ScanCancelled
from app.services.native_storage_service import NativeConfigurationPending


class ScanBusy(NativeConfigurationPending):
    """Another delivery still owns this inventory attempt."""


class CorpusReconciliation:
    def __init__(self, request, database_url, rebuild_id=None):
        self.request, self.url, self.rebuild_id = request, database_url, rebuild_id
        self.job_id, self.scan_id = UUID(request['job_id']), UUID(request['scan_id'])

    @contextmanager
    def transaction(self, *, indexing=False):
        with psycopg.connect(self.url, row_factory=dict_row) as conn:
            if indexing:
                conn.execute('SELECT pg_advisory_xact_lock(%s)', (INDEXING_GATE,))
            row = conn.execute('SELECT status,scan_id FROM indexing.bulk_index_jobs WHERE id=%s FOR UPDATE',
                               (self.job_id,)).fetchone()
            if not row or row['scan_id'] != self.scan_id or row['status'] not in ('preparing','running'):
                raise ScanCancelled('The scan was cancelled or replaced.')
            if self.rebuild_id:
                parent = conn.execute('SELECT status,activated,scan_job_id FROM indexing.embedding_rebuild_jobs WHERE id=%s',
                                      (self.rebuild_id,)).fetchone()
                if (not parent or parent['activated'] or parent['status'] not in ('queued','running','review')
                        or parent['scan_job_id'] != self.job_id):
                    raise ScanCancelled('The full rebuild was cancelled or replaced.')
            yield conn

    def validate(self):
        """Scope and source identity are checked before resuming each phase."""
        from app.dataservices.crawl_scope_service import CrawlScopeService
        from app.services.native_file_service import NativeFileService
        from app.services.file_scanner import FileScanner
        from app.services.mount_identity_service import MountIdentityService
        from shared.crawl_rules import global_exclude_patterns
        frozen, _ = BulkIndexJobService(self.url)._load_scope(self.job_id)
        current = CrawlScopeService(self.url).get_scope().resolved_folders()
        saved = {str(f.folder_id): f.to_dict() for f in frozen.resolved_folders()}
        relevant = {str(f.folder_id): f.to_dict() for f in current if str(f.folder_id) in saved or any(
            f.source_id == root.source_id and FileScanner._is_within(Path(f.root_path),Path(root.root_path))
            for root in frozen.resolved_folders() if root.is_active)}
        if saved != relevant:
            raise ValueError('Folder configuration changed. Cancel and start a fresh scan before removing files.')
        stamps = {'exclude_patterns': list(global_exclude_patterns())}
        for root in self.request['roots']:
            if root['source_type'] == 'native_agent':
                meta = NativeFileService().inspect(root['source_id'], root['relative_path'] or '.')
                # Generation is revision:volume:file-id:mtime:size. Directory
                # contents may change; its identity and configuration must not.
                stamps[root['root_path']] = [':'.join(meta['generation'].split(':')[:3]),
                                             ':'.join(meta['identity'].split(':')[:2])]
            else:
                mount = MountIdentityService()
                identity = mount.source_mount_identity()
                stat = Path(root['root_path']).stat()
                stamps[root['root_path']] = [identity, stat.st_dev, stat.st_ino]
        with self.transaction() as conn:
            row = conn.execute('SELECT identities FROM indexing.corpus_scan_runs WHERE scan_id=%s', (self.scan_id,)).fetchone()
            if row and row['identities'] != stamps:
                raise ValueError('Source identity changed. Cancel and start a fresh scan before removing files.')
            conn.execute('INSERT INTO indexing.corpus_scan_runs(scan_id,job_id,roots,identities) VALUES (%s,%s,%s,%s) '
                         'ON CONFLICT DO NOTHING', (self.scan_id,self.job_id,Jsonb(self.request['roots']),Jsonb(stamps)))

    def state(self):
        with self.transaction() as conn:
            return conn.execute('SELECT * FROM indexing.corpus_scan_runs WHERE scan_id=%s', (self.scan_id,)).fetchone()

    def phase(self, conn, value):
        conn.execute('UPDATE indexing.corpus_scan_runs SET phase=%s WHERE scan_id=%s', (value,self.scan_id))
        conn.execute('UPDATE indexing.bulk_index_jobs SET phase=%s,updated_at=now() WHERE id=%s', (value,self.job_id))

    def observe(self, batch):
        with self.transaction() as conn:
            row = conn.execute('SELECT discovered FROM indexing.corpus_scan_runs WHERE scan_id=%s AND phase=\'scanning\' FOR UPDATE',
                               (self.scan_id,)).fetchone()
            if not row: raise ScanCancelled('Scan phase changed.')
            count = row['discovered']
            for cursor,path,folder_id in batch:
                added = conn.execute('INSERT INTO indexing.corpus_scan_files(scan_id,file_path,folder_id,ordinal) '
                    'VALUES (%s,%s,%s,%s) ON CONFLICT(scan_id,file_path) DO NOTHING RETURNING ordinal',
                    (self.scan_id,path,folder_id,count+1)).fetchone()
                if added: count += 1
            conn.execute('UPDATE indexing.corpus_scan_runs SET cursor=%s,discovered=%s WHERE scan_id=%s',
                         (Jsonb(batch[-1][0]),count,self.scan_id))
            conn.execute('UPDATE indexing.bulk_index_jobs SET discovered_count=%s,updated_at=now() WHERE id=%s',
                         (count,self.job_id))

    def scanned(self):
        with self.transaction() as conn:
            self.phase(conn,'reconciling')
            conn.execute('UPDATE indexing.bulk_index_jobs SET traversal_completed_at=now(),discovery_completed_at=now() WHERE id=%s',
                         (self.job_id,))

    def reconcile_batch(self):
        with self.transaction(indexing=True) as conn:
            state = conn.execute('SELECT * FROM indexing.corpus_scan_runs WHERE scan_id=%s', (self.scan_id,)).fetchone()
            rows = conn.execute('SELECT * FROM indexing.corpus_scan_files WHERE scan_id=%s AND ordinal>%s ORDER BY ordinal LIMIT 100',
                                (self.scan_id,state['reconciled'])).fetchall()
            if not rows:
                self.phase(conn,'deleting'); return False
            added = 0
            for row in rows:
                result = conn.execute('INSERT INTO indexing.documents(file_path,file_name,folder_id) VALUES (%s,%s,%s) '
                    'ON CONFLICT(file_path) DO UPDATE SET folder_id=EXCLUDED.folder_id,last_discovered_at=clock_timestamp() '
                    'RETURNING (xmax=0) AS added', (row['file_path'],Path(row['file_path']).name,row['folder_id'])).fetchone()
                added += int(result['added'])
            conn.execute('UPDATE indexing.corpus_scan_runs SET reconciled=%s,new_files=new_files+%s WHERE scan_id=%s',
                         (rows[-1]['ordinal'],added,self.scan_id))
            conn.execute('UPDATE indexing.bulk_index_jobs SET new_count=new_count+%s WHERE id=%s',(added,self.job_id))
            return True

    def in_scope(self, path):
        from app.services.file_scanner import FileScanner
        from shared.crawl_rules import global_exclude_patterns
        for root in self.request['roots']:
            base = Path(root['root_path'])
            if not FileScanner._is_within(Path(path),base): continue
            from app.services.native_file_service import source_path
            excluded = [source_path(root['source_id'],p) if root['source_type']=='native_agent' else p
                        for p in root['excluded_roots']]
            if any(FileScanner._is_within(Path(path),Path(p)) for p in excluded): continue
            if FileScanner._match_rules(Path(path),tuple(root['include_patterns']),
                    tuple([*global_exclude_patterns(),*root['exclude_patterns']]),base) is not None:
                return True
        return False

    def delete_batch(self):
        from app.services.embedding_rebuild_service import EmbeddingRebuildService
        from app.services.persistence_service import PersistenceService
        with self.transaction() as conn:
            state = conn.execute('SELECT * FROM indexing.corpus_scan_runs WHERE scan_id=%s', (self.scan_id,)).fetchone()
            rows = conn.execute('SELECT d.file_path,d.id,d.xmin::text AS revision FROM indexing.documents d WHERE d.file_path>%s '
                'AND d.created_at < (SELECT scan_started_at FROM indexing.bulk_index_jobs WHERE id=%s) '
                'AND NOT EXISTS(SELECT 1 FROM indexing.corpus_scan_files f WHERE f.scan_id=%s AND f.file_path=d.file_path) '
                'ORDER BY d.file_path LIMIT 100', (state['delete_cursor'],self.job_id,self.scan_id)).fetchall()
            if not rows:
                self.phase(conn,'publishing'); return False
        # Native metadata requests may stall. If a file changes during this check,
        # its newer database revision takes precedence over this scan's observation.
        missing = [row for row in rows if self.in_scope(row['file_path'])
                   and not EmbeddingRebuildService._file_exists(row['file_path'])]
        with self.transaction(indexing=bool(missing)) as conn:
            deleted = 0
            for row in missing:
                current = conn.execute('SELECT id FROM indexing.documents WHERE id=%s AND xmin::text=%s FOR UPDATE',
                                       (row['id'],row['revision'])).fetchone()
                if current:
                    PersistenceService(connection=conn).delete_document(row['file_path'])
                    deleted += 1
            conn.execute('UPDATE indexing.corpus_scan_runs SET delete_cursor=%s,deleted=deleted+%s WHERE scan_id=%s',
                         (rows[-1]['file_path'],deleted,self.scan_id))
            conn.execute('UPDATE indexing.bulk_index_jobs SET delete_count=delete_count+%s,deleted_count=deleted_count+%s,'
                         'completed_count=completed_count+%s WHERE id=%s', (deleted,deleted,deleted,self.job_id))
            if self.rebuild_id:
                conn.execute('UPDATE indexing.embedding_rebuild_jobs SET deleted_count=deleted_count+%s WHERE id=%s',
                             (deleted,self.rebuild_id))
            return True

    def publication_batch(self):
        with self.transaction() as conn:
            return conn.execute('SELECT f.* FROM indexing.corpus_scan_files f JOIN indexing.corpus_scan_runs s USING(scan_id) '
                'WHERE scan_id=%s AND f.ordinal>s.published ORDER BY ordinal LIMIT 100', (self.scan_id,)).fetchall()

    def published(self, ordinal):
        """Commit the confirmed publication cursor and visible submitted count together, including on replay."""
        with self.transaction() as conn:
            conn.execute('UPDATE indexing.corpus_scan_runs SET published=GREATEST(published,%s) WHERE scan_id=%s',
                         (ordinal,self.scan_id))
            conn.execute('UPDATE indexing.bulk_index_jobs SET upsert_count=GREATEST(upsert_count,%s),updated_at=now() '
                         'WHERE id=%s', (ordinal,self.job_id))

    def finish(self):
        completed = None
        with self.transaction(indexing=bool(self.rebuild_id)) as conn:
            if self.rebuild_id:
                conn.execute('INSERT INTO indexing.embedding_rebuild_items(job_id,document_id,source_generation_id) '
                    'SELECT %s,d.id,d.embedding_generation_id FROM indexing.corpus_scan_files f '
                    'JOIN indexing.documents d ON d.file_path=f.file_path WHERE f.scan_id=%s ON CONFLICT DO NOTHING',
                    (self.rebuild_id,self.scan_id))
            self.phase(conn,'complete' if self.rebuild_id else 'indexing')
            conn.execute('UPDATE indexing.bulk_index_jobs SET status=%s,upsert_count=discovered_count,'
                         'updated_at=now() WHERE id=%s', ('completed' if self.rebuild_id else 'running',self.job_id))
            if not self.rebuild_id: completed = BulkIndexJobService._complete_ready(conn,self.job_id)
        BulkIndexJobService.record_completion(completed)


async def run_corpus_scan(request, database_url, *, heartbeat=lambda:None, publisher=None, rebuild_id=None, source=None):
    source = source or scan_files
    service = CorpusReconciliation(request,database_url,rebuild_id)
    # A session lease fences duplicate scan deliveries without holding the
    # indexing gate during network traversal. Cancellation is checked per batch.
    with psycopg.connect(database_url,autocommit=True) as lease:
        locked = lease.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,17))', (str(service.scan_id),)).fetchone()[0]
        if not locked: raise ScanBusy('This scan is already running; retry after its owner finishes.')
        try:
            def pulse():
                heartbeat()
                lease.execute('SELECT 1')  # Losing this connection loses ownership.
            await asyncio.to_thread(service.validate)
            state = await asyncio.to_thread(service.state)
            if state['phase']=='scanning':
                batch=[]; buffered=0
                budget=int(os.environ.get('SCAN_BUFFER_BYTES',str(4*1024*1024)))
                async for cursor,path,folder in source(request,state['cursor']):
                    pulse()
                    size=len(path.encode('utf-8'))+len(str(cursor).encode('utf-8'))+128
                    if size>budget: raise ValueError('A scan record exceeds SCAN_BUFFER_BYTES.')
                    if batch and buffered+size>budget:
                        await asyncio.to_thread(service.observe,batch); batch=[]; buffered=0
                    batch.append((cursor,path,folder)); buffered+=size
                    if len(batch)>=100:
                        await asyncio.to_thread(service.observe,batch); batch=[]; buffered=0
                if batch: await asyncio.to_thread(service.observe,batch)
                await asyncio.to_thread(service.validate)
                await asyncio.to_thread(service.scanned)
            state = await asyncio.to_thread(service.state)
            if state['phase']=='reconciling':
                while await asyncio.to_thread(service.reconcile_batch): pulse()
            state = await asyncio.to_thread(service.state)
            if state['phase']=='deleting':
                while True:
                    pulse(); await asyncio.to_thread(service.validate)
                    if not await asyncio.to_thread(service.delete_batch): break
            if not rebuild_id:
                from shared.rabbitmq import submit_file
                while rows := await asyncio.to_thread(service.publication_batch):
                    pulse(); await asyncio.to_thread(service.validate)
                    events=[]
                    for row in rows:
                        event=BulkIndexJobService._task(service.job_id,request['run_number'],service.scan_id,
                            row['file_path'],'update',row['folder_id'],request['force_reindex'])
                        if request.get('retry_incomplete'): event['retry_incomplete']=True
                        events.append(event)
                    # A failed batch may redeliver confirmed messages; stable IDs
                    # and file receipts prevent processing them twice.
                    await asyncio.gather(*(submit_file(publisher,event) for event in events))
                    pulse(); await asyncio.to_thread(service.published,rows[-1]['ordinal'])
            pulse(); await asyncio.to_thread(service.validate)
            await asyncio.to_thread(service.finish)
        finally:
            lease.execute('SELECT pg_advisory_unlock(hashtextextended(%s,17))',(str(service.scan_id),))
