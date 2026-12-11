"""EmbeddingRebuildService schedules and resumes index rebuilds, reading source files, calling embedding providers and persisting versioned results in PostgreSQL."""
from __future__ import annotations
import json
import logging
import errno
import os
from uuid import UUID, uuid4
from urllib.error import HTTPError

import psycopg
from app.core.config import settings
from app.services.embedding_preparation import prepare_chunks, resolve_preparation
from app.services.embedding_overflow import embed_with_overflow_recovery
from app.services.index_version_service import (
    INDEXING_GATE, IndexVersionService, IndexVersionError, validate_profile,
    write_chunk, finish_document, save_active_profile)
from shared.file_size_policy import BYTES_PER_MB, FileTooLarge, check_size, read_limit_mb
from shared.embedding_space import embedding_space

logger = logging.getLogger(__name__)
PENDING = ('queued', 'running', 'failed', 'paused', 'review')


class EmbeddingRebuildError(RuntimeError):
    pass


class MissingStoredText(ValueError):
    pass


class WaitingForSource(OSError):
    pass


def failure_policy(error, attempts):
    """Return item state, job pause, retry delay, classification. Never guess by prose."""
    from app.services.file_runner import transient, retry_after
    from app.dataservices.bifrost_model_service import BifrostModelResolutionError
    from app.services.pipeline_steps import EmbeddingCapacityBusy
    if isinstance(error, MissingStoredText):
        return 'failed', False, None, 'missing_text'
    if isinstance(error, WaitingForSource):
        return 'waiting', False, min(3600,60 * 2**min(attempts-1,6)), 'source'
    if isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT, errno.EIO):
        return 'pending', True, None, 'storage'
    if isinstance(error, EmbeddingCapacityBusy):
        return 'pending', True, 60, 'capacity'
    seen, cause = set(), error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        status = getattr(cause,'code',None) or getattr(cause,'status_code',None)
        if status == 429:
            delay = max(60, retry_after(cause) if isinstance(cause,HTTPError) else 60)
            return 'pending', True, delay, 'rate_limit'
        if status in (401,403,404) or (isinstance(status,int) and status >= 500):
            return 'pending', True, None, 'provider'
        cause = cause.__cause__ or cause.__context__
    if isinstance(error,(psycopg.Error, IndexVersionError, BifrostModelResolutionError)) or transient(error):
        return 'pending', True, None, 'service'
    if isinstance(error,(ValueError,TypeError)):
        return 'failed', False, None, 'document'
    if attempts >= 3:
        return 'failed', False, None, 'document'
    return 'pending', False, (60 if attempts == 1 else 300), 'document'


class EmbeddingRebuildService:
    def __init__(self, database_url=None, *, audit_context=None):
        self.database_url = database_url or settings.database_url
        self.audit_context = audit_context

    def latest(self):
        with psycopg.connect(self.database_url) as conn:
            row=conn.execute("SELECT id,status,error_message,target_profile,operation,activated,index_id,deleted_count,scan_job_id,in_place,size_skipped_count,last_size_skip "
                "FROM indexing.embedding_rebuild_jobs ORDER BY "
                "CASE WHEN status<>'cancelled' AND (index_id=(SELECT id FROM indexing.index_versions WHERE role='active') "
                "OR (NOT activated AND status IN ('queued','running','paused','failed','review'))) THEN 0 ELSE 1 END, "
                "created_at DESC LIMIT 1").fetchone()
            if not row:
                return None
            result=dict(zip(('id','status','error','target_profile','operation','activated','index_id','deleted_count','scan_job_id','in_place','size_skipped_count','last_size_skip'),row))
            scan = conn.execute('SELECT phase,discovered_count,status,new_count FROM indexing.bulk_index_jobs WHERE id=%s',
                                (result['scan_job_id'],)).fetchone() if result['scan_job_id'] else None
            result['phase'] = ('complete' if result['status']=='completed' else 'rebuilding') if not scan or scan[2]=='completed' else scan[0]
            if result['operation']=='full' and not result['scan_job_id'] and result['status']!='completed':
                result['phase']='scanning'
            result['discovered_count'] = scan[1] if scan else 0
            result['new_files'] = scan[3] if scan else 0
            counts=dict(conn.execute('SELECT status,count(*) FROM indexing.embedding_rebuild_items '
                                    'WHERE job_id=%s GROUP BY status',(row[0],)).fetchall())
            errors=conn.execute('SELECT d.file_path,i.error_kind,i.error_message FROM indexing.embedding_rebuild_items i '
                'JOIN indexing.documents d ON d.id=i.document_id WHERE i.job_id=%s AND i.error_message IS NOT NULL '
                'ORDER BY d.file_path LIMIT 100',(row[0],)).fetchall()
        result.update(id=str(row[0]),total_count=sum(counts.values())+result['deleted_count']+result['size_skipped_count'],completed_count=counts.get('completed',0),
            failed_count=counts.get('failed',0),waiting_count=counts.get('waiting',0),pending_count=counts.get('pending',0),
            errors=[dict(zip(('path','kind','message'),e)) for e in errors])
        return result

    def active(self,conn):
        return conn.execute("SELECT EXISTS(SELECT 1 FROM indexing.embedding_rebuild_jobs "
            "WHERE NOT activated AND status IN ('queued','running','failed','paused','review'))").fetchone()[0]

    def schedule(self,target,*,operation='reindex',replace=False):
        if operation not in ('reindex','full'):
            raise EmbeddingRebuildError('Choose re-index or full rebuild.')
        profile=resolve_preparation(target)
        with psycopg.connect(self.database_url) as conn:
            conn.execute('SELECT pg_advisory_xact_lock(%s)',(INDEXING_GATE,))
            current=conn.execute("SELECT id,profile FROM indexing.index_versions WHERE role='active' FOR UPDATE").fetchone()
            # The old provider need not be reachable to re-embed its retained text.
            # Migrated baseline vectors retain their original embedding-space markers.
            existing=conn.execute("SELECT id,target_profile,operation,index_id FROM indexing.embedding_rebuild_jobs "
                "WHERE NOT activated AND status IN ('queued','running','failed','paused','review') FOR UPDATE").fetchone()
            if existing:
                if existing[1] == profile and existing[2] == operation and not replace:
                    return self.latest()
                if not replace:
                    raise EmbeddingRebuildError('Confirm Replace pending operation to change the chosen model.')
                self._cancel(conn,existing[0],existing[3])
            # A compatible model can replace one document at a time. Model changes
            # still need a separate index so searches switch atomically.
            in_place = bool(current and current[1]['route_type'] == profile['route_type']
                            and embedding_space(current[1]) == embedding_space(profile))
            index_id,job_id=(current[0] if in_place else uuid4()),uuid4()
            if not in_place:
                conn.execute("INSERT INTO indexing.index_versions(id,role,profile) VALUES (%s,'building',%s::jsonb)",
                             (index_id,json.dumps(profile)))
            conn.execute("INSERT INTO indexing.embedding_rebuild_jobs(id,index_id,target_profile,target_space,status,operation,in_place,audit_context) "
                "VALUES (%s,%s,%s::jsonb,%s,'queued',%s,%s,%s::jsonb)",(job_id,index_id,json.dumps(profile),embedding_space(profile),operation,in_place,
                json.dumps(self.audit_context.snapshot()) if self.audit_context else None))
            # Re-embedding uses known text; full rebuild must discover the corpus first.
            conn.execute('INSERT INTO indexing.embedding_rebuild_items(job_id,document_id,source_generation_id) '
                'SELECT %s,d.id,COALESCE(m.generation_id,(SELECT t.generation_id FROM indexing.index_text_chunks t '
                'WHERE t.document_id=d.id ORDER BY t.created_at DESC,t.generation_id LIMIT 1),d.embedding_generation_id) '
                'FROM indexing.documents d LEFT JOIN indexing.index_documents m ON m.document_id=d.id AND m.index_id=%s '
                'JOIN crawl.folders f ON f.id=d.folder_id AND f.is_active WHERE %s',
                (job_id,current[0] if current else None,operation=='reindex'))
        return self.latest()

    def defer(self,conn,event):
        if event.get('operation')=='delete' or not self.active(conn):
            return False
        conn.execute('INSERT INTO indexing.embedding_rebuild_deferred(file_path,event,state,updated_at) '
            "VALUES (%s,%s::jsonb,'pending',now()) ON CONFLICT(file_path) DO UPDATE SET "
            "event=EXCLUDED.event,state='pending',updated_at=now()",(event['file_path'],json.dumps(event,default=str)))
        return True

    @staticmethod
    def _cancel(conn,job_id,index_id):
        conn.execute("UPDATE indexing.bulk_index_jobs SET status='cancelled',completed_at=now() WHERE id IN "
                     '(SELECT scan_job_id FROM indexing.embedding_rebuild_jobs WHERE id=%s)',(job_id,))
        conn.execute("UPDATE indexing.embedding_rebuild_jobs SET status='cancelled',completed_at=now() WHERE id=%s",(job_id,))
        conn.execute("DELETE FROM indexing.index_versions WHERE id=%s AND role='building'",(index_id,))
        conn.execute('DELETE FROM indexing.embedding_rebuild_chunks WHERE job_id=%s',(job_id,))

    def cancel(self,job_id):
        with psycopg.connect(self.database_url) as conn:
            conn.execute('SELECT pg_advisory_xact_lock(%s)',(INDEXING_GATE,))
            row=conn.execute('SELECT index_id,activated,status FROM indexing.embedding_rebuild_jobs WHERE id=%s FOR UPDATE',(job_id,)).fetchone()
            if not row or row[1] or row[2] not in PENDING:
                raise EmbeddingRebuildError('No pending operation to cancel.')
            self._cancel(conn,job_id,row[0])
        return self.latest()

    def resume(self,job_id):
        with psycopg.connect(self.database_url) as conn:
            conn.execute('SELECT pg_advisory_xact_lock(%s)',(INDEXING_GATE,))
            row=conn.execute('SELECT status,index_id FROM indexing.embedding_rebuild_jobs WHERE id=%s FOR UPDATE',(job_id,)).fetchone()
            if not row or row[0]=='cancelled' or not row[1]:
                raise EmbeddingRebuildError('This operation is no longer available.')
            version = conn.execute('SELECT role FROM indexing.index_versions WHERE id=%s',(row[1],)).fetchone()
            if not version or version[0] not in ('active','building'):
                raise EmbeddingRebuildError('This operation belongs to a retained prior index.')
            conn.execute("UPDATE indexing.embedding_rebuild_items SET status='pending',attempts=0,retry_after=NULL,error_message=NULL "
                "WHERE job_id=%s AND status<>'completed'",(job_id,))
            conn.execute("UPDATE indexing.embedding_rebuild_jobs SET status='running',retry_after=NULL,error_message=NULL WHERE id=%s",(job_id,))
        return self.latest()

    @staticmethod
    def _activate(conn,job_id,profile,*,accept_partial=False):
        try:
            validate_profile(profile)
        except Exception as error:
            raise IndexVersionError('Unable to validate the chosen model: '+str(error)) from error
        row=conn.execute('SELECT index_id,activated,status,in_place FROM indexing.embedding_rebuild_jobs WHERE id=%s FOR UPDATE',(job_id,)).fetchone()
        if not row or row[1] or row[2] not in ('queued','running','review'):
            raise EmbeddingRebuildError('This operation is not ready to switch.')
        scan = conn.execute('SELECT j.operation,b.status FROM indexing.embedding_rebuild_jobs j '
                            'LEFT JOIN indexing.bulk_index_jobs b ON b.id=j.scan_job_id WHERE j.id=%s',(job_id,)).fetchone()
        if scan[0]=='full' and scan[1]!='completed':
            raise EmbeddingRebuildError('The full corpus scan and deletion reconciliation must finish before switching.')
        in_place = row[3]
        total,ready,pending=conn.execute("SELECT count(*),count(*) FILTER(WHERE status='completed'),"
            "count(*) FILTER(WHERE status IN ('pending','waiting')) FROM indexing.embedding_rebuild_items WHERE job_id=%s",(job_id,)).fetchone()
        if in_place:
            if pending:
                raise EmbeddingRebuildError('The in-place operation still has outstanding documents.')
            conn.execute('UPDATE indexing.index_versions SET profile=%s::jsonb WHERE id=%s',
                         (json.dumps(profile),row[0]))
            save_active_profile(conn,profile)
            conn.execute("UPDATE indexing.embedding_rebuild_jobs SET activated=true,status='completed',completed_at=now(),error_message=NULL WHERE id=%s",(job_id,))
            return
        if pending or (total and not ready) or (not accept_partial and ready*100 < total*99):
            raise EmbeddingRebuildError('The operation has insufficient coverage or unfinished retries.')
        from app.services.search_service import query_vector
        query_vector('Index activation availability check', profile)
        IndexVersionService.activate(conn,row[0])
        conn.execute("UPDATE indexing.embedding_rebuild_jobs SET activated=true,status='completed',completed_at=now(),error_message=NULL WHERE id=%s",(job_id,))

    def activate_partial(self,job_id):
        with psycopg.connect(self.database_url) as conn:
            conn.execute('SELECT pg_advisory_xact_lock(%s)',(INDEXING_GATE,))
            row=conn.execute("SELECT target_profile FROM indexing.embedding_rebuild_jobs WHERE id=%s AND status='review' FOR UPDATE",(job_id,)).fetchone()
            if not row:
                raise EmbeddingRebuildError('Only a settled operation can be switched with reduced coverage.')
            if conn.execute("SELECT 1 FROM indexing.embedding_rebuild_jobs j JOIN indexing.index_versions v ON v.id=j.index_id WHERE j.id=%s AND v.role='active'",(job_id,)).fetchone():
                raise EmbeddingRebuildError('In-place operations do not switch indexes.')
            self._activate(conn,job_id,row[0],accept_partial=True)
        return self.latest()

    def _source(self,conn,document_id,generation,operation,limit):
        """Yield saved chunks or freshly parsed source text while enforcing the per-document byte budget."""
        row=conn.execute('SELECT file_path,folder_id FROM indexing.documents WHERE id=%s',(document_id,)).fetchone()
        if operation=='reindex':
            # Metadata is checked before this call; source contents are not reread.
            texts=conn.execute('SELECT chunk_text FROM indexing.index_text_chunks WHERE document_id=%s '
                "AND generation_id=%s AND chunk_text<>'' ORDER BY chunk_index",(document_id,generation)).fetchall()
            if not texts:
                raise MissingStoredText(f'Document {document_id} ({row[0]}) has no stored text; database integrity error.')
            return (t[0] for t in texts)
        from app.services.pipeline_steps import _normalize_file_change, _iter_parsed_chunks
        from app.services.native_storage_service import NativeStorageError
        from app.services.crawl_authorization_service import CrawlAuthorizationError
        def parse():
            try:
                event=_normalize_file_change({'file_path':row[0],'folder_id':str(row[1]),'operation':'update'})
                from app.services.file_identity_service import FileIdentityService
                from pathlib import Path
                check_size(event["source_size_bytes"], limit)
                identity=FileIdentityService(max_bytes=limit).calculate(Path(row[0]))
                event['file_hash']=identity.file_hash
                request={'event':event,'max_bytes':limit}
                yield from _iter_parsed_chunks(request,lambda progress: None)
                # The parser verifies this hash when materializing Native content.
                # Save metadata only if the enclosing document transaction succeeds.
                conn.execute("UPDATE indexing.documents SET status='indexed',file_hash=%s,file_size=%s,mime_type=%s,"
                    'indexed_source_modified_ns=%s,ocr_requested=%s,processed_at=now(),updated_at=now() WHERE id=%s',
                    (identity.file_hash,identity.file_size,identity.mime_type,event.get('source_modified_ns'),
                     request.get('ocr_requested'),document_id))
            except (FileNotFoundError,PermissionError,NativeStorageError,CrawlAuthorizationError) as error:
                raise WaitingForSource(str(error)) from error
        return parse()

    @staticmethod
    def _file_exists(file_path, max_bytes=None):
        """Check current source metadata, distinguishing missing files, size skips and unavailable sources."""
        from app.services.native_file_service import NativeFileService, split_native_path
        from app.services.native_storage_service import NativeStorageError
        from app.services.mount_identity_service import MountIdentityService, MountIdentityError
        from pathlib import Path
        import stat
        try:
            if split_native_path(file_path):
                return NativeFileService().is_file(file_path, max_bytes=max_bytes)
            # Legacy mounted sources must be verified before absence is meaningful.
            mount = MountIdentityService()
            mount.source_mount_identity()
            path = Path(file_path)
            if not path.is_relative_to(mount.runtime_root):
                raise MountIdentityError('The document is outside the configured source root.')
            try:
                metadata = path.stat()
                if stat.S_ISREG(metadata.st_mode):
                    check_size(metadata.st_size, max_bytes)
                    return True
                return False
            except FileNotFoundError:
                return False
        except (OSError, NativeStorageError, MountIdentityError, ValueError) as error:
            raise WaitingForSource(f'Cannot verify source file {file_path}: {error}') from error

    def _process(self,conn,job,item):
        job_id,profile,index_id,operation,activated,in_place=job
        document_id,generation,result_generation,attempts=item
        # A normal file update after switching supersedes recovery for that document.
        member=conn.execute('SELECT generation_id FROM indexing.index_documents WHERE index_id=%s AND document_id=%s',
                            (index_id,document_id)).fetchone()
        if activated and member and not in_place:
            return
        file_path = conn.execute('SELECT file_path FROM indexing.documents WHERE id=%s',
                                 (document_id,)).fetchone()[0]
        limit = read_limit_mb(conn) * BYTES_PER_MB
        if not self._file_exists(file_path, limit):
            from app.services.persistence_service import PersistenceService
            # The caller owns INDEXING_GATE. Deletion and its count commit together;
            # cascading deletion also removes this rebuild item and every old version.
            PersistenceService(connection=conn).delete_document(file_path)
            conn.execute('UPDATE indexing.embedding_rebuild_jobs SET deleted_count=deleted_count+1 WHERE id=%s',
                         (job_id,))
            logger.info('Index operation %s removed confirmed-missing document %s path %s',
                        job_id,document_id,file_path)
            return 'deleted'
        try:
            validate_profile(profile)
        except Exception as error:
            raise IndexVersionError('Unable to validate the chosen model: '+str(error)) from error
        source=self._source(conn,document_id,generation,operation,limit)
        from contextlib import closing
        from app.services.file_runner import embedding_batches
        from app.services.pipeline_steps import _embed_local_batch
        from app.services.embedding_service import EmbeddingService
        size=profile['embedding_batch_size']
        if profile['route_type']=='cloud_bifrost':
            size=min(size,max(1,300000//profile['preparation']['max_tokens']))
        position=0
        def embed(parts):
            if profile['route_type']=='local_fastembed':
                return _embed_local_batch(parts,profile['model_reference'],profile['vector_dimensions'],
                    {'embedding_request_id':f'{job_id}:{document_id}:{position}',
                     'generation_id':str(result_generation), 'file_path':file_path,
                     'chunk_index':position, 'chunk_count':len(parts)},
                    preparation_id=profile['preparation']['preparation_id'])
            return EmbeddingService().embed_cloud_batch(parts,profile['model_reference'],profile['vector_dimensions'],
                chunk_chars=profile.get('chunk_chars'),chunk_target_tokens=profile.get('chunk_target_tokens',400))
        with closing(source):
            prepared=prepare_chunks(source,profile,lambda:None,lambda fn:fn())
            for texts in embedding_batches(prepared,size,profile['vector_dimensions'],
                    int(os.environ.get('PIPELINE_BUFFER_BYTES',str(4*1024*1024))),clean=False):
                for text,vector in embed_with_overflow_recovery(texts,embed):
                    write_chunk(conn,index_id,document_id,result_generation,position,text,vector)
                    position+=1
        if not position:
            raise ValueError('Document produced no extractable text.')
        finish_document(conn,index_id,document_id,result_generation)
        if in_place:
            conn.execute('UPDATE indexing.documents SET preparation_id=%s,embedding_generation_id=%s WHERE id=%s',
                         (profile['generation_preparation_id'],result_generation,document_id))

    def work_once(self):
        from app.services.corpus_reconciliation import ScanBusy
        try:
            if self._discover_full():
                return True
            return self._work_once()
        except ScanBusy:
            return False
        except psycopg.Error as error:
            # A broken transaction/connection cannot record its own pause.
            logger.exception('Index operation database failure; preserving all published versions')
            try:
                with psycopg.connect(self.database_url, connect_timeout=3) as conn:
                    conn.execute("UPDATE indexing.embedding_rebuild_jobs SET status='paused',error_message=%s,retry_after=NULL "
                                 "WHERE status IN ('queued','running')",(str(error)[:4000],))
            except psycopg.Error:
                logger.exception('Database unavailable; outstanding items remain durable for recovery')
            return False

    def _discover_full(self):
        """Run full discovery outside INDEXING_GATE; never queue ordinary file work."""
        import asyncio
        from app.dataservices.crawl_scope_service import CrawlScopeService
        from app.services.bulk_index_job_service import BulkIndexJobService
        from app.services.corpus_reconciliation import run_corpus_scan, ScanBusy
        from app.services.scan_consumer import ScanCancelled
        with psycopg.connect(self.database_url) as conn:
            row = conn.execute("SELECT j.id,j.scan_job_id,j.audit_context FROM indexing.embedding_rebuild_jobs j "
                'LEFT JOIN indexing.bulk_index_jobs b ON b.id=j.scan_job_id '
                "WHERE j.operation='full' AND NOT j.activated AND j.status IN ('queued','running','review') "
                "AND (b.status IS DISTINCT FROM 'completed') ORDER BY j.created_at DESC LIMIT 1").fetchone()
        if not row: return False
        job_id,scan_job_id,snapshot=row
        from shared.audit_context import AuditContext
        initiator = AuditContext(**snapshot) if snapshot else AuditContext.unavailable()
        try:
            if not scan_job_id:
                scope=CrawlScopeService(self.database_url).get_scope()
                with psycopg.connect(self.database_url) as conn:
                    conn.execute('SELECT pg_advisory_xact_lock(%s)',(INDEXING_GATE,))
                    current=conn.execute("SELECT scan_job_id FROM indexing.embedding_rebuild_jobs WHERE id=%s "
                        "AND NOT activated AND status IN ('queued','running','review') FOR UPDATE",(job_id,)).fetchone()
                    if not current: return True
                    scan_job_id=current[0]
                    if not scan_job_id:
                        scan_job_id=BulkIndexJobService(self.database_url,connection=conn).create(scope,force_reindex=True,
                            audit_context=initiator).job_id
                        conn.execute('UPDATE indexing.embedding_rebuild_jobs SET scan_job_id=%s WHERE id=%s',(scan_job_id,job_id))
            jobs=BulkIndexJobService(self.database_url)
            prepared=jobs.prepare_scan(scan_job_id)
            asyncio.run(run_corpus_scan(prepared,self.database_url,rebuild_id=job_id))
        except ScanCancelled:
            pass  # Cancellation/replacement already owns the durable state.
        except ScanBusy:
            raise
        except Exception as error:
            logger.exception('Full rebuild %s corpus reconciliation failed',job_id)
            with psycopg.connect(self.database_url) as conn:
                conn.execute("UPDATE indexing.embedding_rebuild_jobs SET status='paused',error_message=%s,retry_after=NULL "
                    "WHERE id=%s AND NOT activated AND status IN ('queued','running','review')",
                    (f'Corpus scan/reconciliation failed: {error}. Restore source access and retry; changed scope requires a fresh rebuild.'[:4000],job_id))
        return True

    def _work_once(self):
        IndexVersionService(self.database_url).cleanup()
        with psycopg.connect(self.database_url) as conn:
            # Serializes cancellation/switching and ordinary writes. Crashes roll back one document.
            conn.execute('SELECT pg_advisory_xact_lock(%s)',(INDEXING_GATE,))
            job=conn.execute("SELECT j.id,j.target_profile,j.index_id,j.operation,j.activated,j.in_place FROM indexing.embedding_rebuild_jobs j "
                'JOIN indexing.index_versions v ON v.id=j.index_id '
                "WHERE j.status IN ('queued','running','review','completed','paused') "
                "AND ((NOT j.activated AND v.role IN ('building','active')) OR (j.activated AND v.role='active')) "
                "AND (j.status<>'paused' OR j.retry_after<=now()) "
                "ORDER BY j.created_at DESC LIMIT 1 FOR UPDATE OF j").fetchone()
            if not job:
                return self.publish_deferred()
            job_id,profile,index_id,operation,activated,in_place=job
            item=conn.execute("SELECT document_id,source_generation_id,result_generation_id,attempts FROM indexing.embedding_rebuild_items "
                "WHERE job_id=%s AND status IN ('pending','waiting') AND (retry_after IS NULL OR retry_after<=now()) "
                "ORDER BY (status='waiting'),document_id LIMIT 1 FOR UPDATE",(job_id,)).fetchone()
            if not item:
                total,ready,pending=conn.execute("SELECT count(*),count(*) FILTER(WHERE status='completed'),"
                    "count(*) FILTER(WHERE status='pending') FROM indexing.embedding_rebuild_items WHERE job_id=%s",(job_id,)).fetchone()
                if not activated and not pending:
                    waiting=conn.execute("SELECT EXISTS(SELECT 1 FROM indexing.embedding_rebuild_items "
                        "WHERE job_id=%s AND status='waiting')",(job_id,)).fetchone()[0]
                    if not waiting and (in_place or (ready or not total) and ready*100>=total*99):
                        try:
                            with conn.transaction():
                                conn.execute("UPDATE indexing.embedding_rebuild_jobs SET status='running' WHERE id=%s",(job_id,))
                                self._activate(conn,job_id,profile)
                        except Exception as error:
                            _,_,delay,_=failure_policy(error,1)
                            conn.execute("UPDATE indexing.embedding_rebuild_jobs SET status='paused',error_message=%s,"
                                         "retry_after=CASE WHEN %s::integer IS NULL THEN NULL ELSE now()+make_interval(secs=>%s) END WHERE id=%s",
                                         (str(error)[:4000],delay,delay,job_id))
                    else:
                        conn.execute("UPDATE indexing.embedding_rebuild_jobs SET status=%s WHERE id=%s",
                                     ('running' if in_place else 'review',job_id))
                elif activated:
                    conn.execute("UPDATE indexing.embedding_rebuild_jobs SET status='completed' WHERE id=%s",(job_id,))
                # Commit before publishing, which opens a separate transaction.
                activated_now = conn.execute('SELECT activated,audit_context FROM indexing.embedding_rebuild_jobs WHERE id=%s', (job_id,)).fetchone()
                conn.commit()
                if not activated and activated_now[0]:
                    from shared.audit_context import AuditContext
                    from shared.audit_operations import record_sync
                    context = AuditContext(**activated_now[1]) if activated_now[1] else AuditContext.unavailable()
                    record_sync(context, 'index.activate', 'succeeded', 'COMPLETED', str(job_id), required=False)
                return self.publish_deferred()
            try:
                with conn.transaction():
                    outcome=self._process(conn,job,item)
                    if outcome != 'deleted':
                        conn.execute("UPDATE indexing.embedding_rebuild_items SET status='completed',error_message=NULL,retry_after=NULL,error_kind=NULL WHERE job_id=%s AND document_id=%s",
                                     (job_id,item[0]))
                conn.execute("UPDATE indexing.embedding_rebuild_jobs SET status=%s,retry_after=NULL,error_message=NULL WHERE id=%s",
                             ('completed' if activated else 'running',job_id))
            except FileTooLarge as error:
                # The savepoint discarded partial embeddings. Removing the source document
                # cascades to all index versions and the rebuild item in this transaction.
                from app.services.persistence_service import PersistenceService
                path = conn.execute("SELECT file_path FROM indexing.documents WHERE id=%s", (item[0],)).fetchone()[0]
                persistence = PersistenceService(connection=conn)
                persistence.delete_document(path)
                persistence.clear_retry_failure(path)
                conn.execute("UPDATE indexing.embedding_rebuild_jobs SET size_skipped_count=size_skipped_count+1, "
                             "last_size_skip=%s WHERE id=%s", (f"{path}: {error}", job_id))
            except Exception as error:
                state,pause,delay,kind=failure_policy(error,item[3]+1)
                path=conn.execute('SELECT file_path FROM indexing.documents WHERE id=%s',(item[0],)).fetchone()
                logger.error('Index operation %s document %s path %s: %s (%s)',job_id,item[0],path[0] if path else '',error,kind)
                conn.execute('UPDATE indexing.embedding_rebuild_items SET status=%s,attempts=attempts+%s,error_kind=%s,error_message=%s,'
                    'retry_after=CASE WHEN %s::integer IS NULL THEN NULL ELSE now()+make_interval(secs=>%s) END WHERE job_id=%s AND document_id=%s',
                    (state,0 if pause else 1,kind,str(error)[:4000],delay,delay,job_id,item[0]))
                conn.execute('UPDATE indexing.embedding_rebuild_jobs SET status=%s,error_message=%s,'
                    'retry_after=CASE WHEN %s::integer IS NULL THEN NULL ELSE now()+make_interval(secs=>%s) END WHERE id=%s',
                    ('paused' if pause else ('completed' if activated else 'running'),str(error)[:4000] if pause else None,delay if pause else None,delay if pause else None,job_id))
        return True

    def publish_deferred(self) -> bool:
        with psycopg.connect(self.database_url) as conn:
            if self.active(conn):
                return False
            row = conn.execute("SELECT file_path,event FROM indexing.embedding_rebuild_deferred "
                               "WHERE state='pending' ORDER BY updated_at LIMIT 1 FOR UPDATE SKIP LOCKED").fetchone()
            if row is None:
                return False
            event = dict(row[1])
            event['message_id'] = str(uuid4())
            for key in ('bulk_job_id','bulk_run_number','scan_id'):
                event.pop(key, None)
            from shared.rabbitmq import TaskPublisher
            publisher = TaskPublisher()
            try:
                publisher.start_file_change(event)
            finally:
                publisher.close()
            conn.execute('DELETE FROM indexing.embedding_rebuild_deferred WHERE file_path=%s', (row[0],))
        return True
