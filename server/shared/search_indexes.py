"""Manage PostgreSQL indexes for online search without reprocessing documents.

SearchIndexes.tick reconciles and builds indexes using the database's effective
resource settings. It reads and writes the index registry and runs index DDL.
"""
import hashlib
import logging
import math
import queue
import statistics
import threading
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from shared.embedding_space import embedding_space

LOCK = 784112309452
TIMING_LOCK = 784112309453
_timings = queue.Queue(maxsize=100)
_writer_lock = threading.Lock()
_writer = None
METADATA = {
    'rr_search_documents_reverse': ('Document membership', 'index_documents', '(document_id, index_id)'),
    'rr_search_vectors_reverse': ('Document generations', 'index_vectors', '(document_id, generation_id, chunk_index)'),
    'rr_search_filename_contains': ('Filename substring', 'documents', 'USING gin (lower(file_name) gin_trgm_ops)'),
    'rr_search_path_prefix': ('Path prefix', 'documents', '(lower(file_path) text_pattern_ops)'),
}


def vector_spec(version, profile):
    version = UUID(str(version))
    dimensions = profile['vector_dimensions']
    if type(dimensions) is not int or dimensions < 1:
        raise ValueError('Invalid embedding dimensions')
    space = embedding_space(profile)
    kind = 'vector' if dimensions <= 2000 else 'halfvec' if dimensions <= 4000 else None
    identity = hashlib.sha256(f'{version}:{space}:{dimensions}:hnsw-v1'.encode()).hexdigest()[:24]
    name = 'rr_search_hnsw_' + identity
    predicate = sql.SQL('index_id = {} AND embedding_space = {} AND vector_dims(embedding) = {}').format(
        sql.Literal(version), sql.Literal(space), sql.Literal(dimensions))
    # CASE also protects against evaluation of a cast before a WHERE filter.
    expression = sql.SQL('(CASE WHEN vector_dims(embedding) = {} THEN embedding END)::{}({})').format(
        sql.Literal(dimensions), sql.SQL(kind or 'vector'), sql.Literal(dimensions))
    definition = sql.SQL('CREATE INDEX CONCURRENTLY {} ON indexing.index_vectors USING hnsw (({}) {}) '
                         'WITH (m=16, ef_construction=64) WHERE {}').format(
        sql.Identifier(name), expression, sql.SQL((kind or 'vector') + '_cosine_ops'), predicate).as_string()
    return dict(name=name, version_id=version, purpose=f'Cosine search ({dimensions} dimensions)',
                definition=definition if kind else '', expression=expression, predicate=predicate, supported=bool(kind))


def catalog(conn, name):
    return conn.execute("SELECT i.indisvalid AND i.indisready AS valid, pg_get_indexdef(c.oid) AS definition "
        "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_index i ON i.indexrelid=c.oid "
        "WHERE n.nspname='indexing' AND c.relname=%s", (name,)).fetchone()


def available(conn, spec):
    if not spec['supported']:
        return False, 'unsupported_dimensions'
    exact = conn.execute('SELECT exact_only FROM indexing.search_acceleration_settings').fetchone()
    if exact and exact[0] is True:
        return False, 'administrator_exact'
    row = conn.execute("SELECT j.state='ready' AND i.indisvalid AND i.indisready "
        "AND j.installed_definition=pg_get_indexdef(c.oid) AND j.definition=%s "
        "FROM indexing.search_index_jobs j JOIN pg_namespace n ON n.nspname='indexing' "
        "JOIN pg_class c ON c.relnamespace=n.oid AND c.relname=j.name JOIN pg_index i ON i.indexrelid=c.oid "
        "WHERE j.name=%s", (spec['definition'], spec['name'])).fetchone()
    return (True, '') if row and row[0] is True else (False, 'index_not_ready')


class SearchIndexes:
    def __init__(self, database_url):
        self.url = database_url
        self.connection = None
        self.stopping = threading.Event()

    def cancel(self):
        self.stopping.set()
        connection = self.connection
        if connection is not None:
            try:
                connection.cancel_safe(timeout=2)
            except psycopg.Error:
                pass

    def tick(self):
        with psycopg.connect(self.url, autocommit=True, row_factory=dict_row, connect_timeout=3) as conn:
            self.connection = conn
            try:
                if self.stopping.is_set():
                    return False
                if not conn.execute('SELECT pg_try_advisory_lock(%s) AS locked', (LOCK,)).fetchone()['locked']:
                    return False
                return self._tick(conn)
            finally:
                self.connection = None

    def _tick(self, conn):
        conn.execute("SET lock_timeout='5s'")
        versions = conn.execute("SELECT id,profile,role FROM indexing.index_versions ORDER BY "
            "CASE role WHEN 'active' THEN 0 WHEN 'building' THEN 1 ELSE 2 END").fetchall()
        vectors = [vector_spec(v['id'], v['profile']) for v in versions]
        metadata = [dict(name=name, version_id=None, purpose=purpose, supported=True,
            definition=f'CREATE INDEX CONCURRENTLY {name} ON indexing.{table} {suffix}')
            for name, (purpose, table, suffix) in METADATA.items()]
        desired = ([vectors[0]] + metadata + vectors[1:]) if vectors else metadata
        names = [s['name'] for s in desired]
        conn.execute("DELETE FROM indexing.search_timings WHERE recorded_at < now()-interval '24 hours'")
        # Registry ownership, not a name prefix, determines which indexes may be dropped.
        for old in conn.execute('SELECT name,owned,installed_definition FROM indexing.search_index_jobs WHERE NOT (name=ANY(%s))', (names,)).fetchall():
            actual = catalog(conn, old['name'])
            if old['owned'] and actual and (not actual['valid'] or actual['definition'] == old['installed_definition']):
                conn.execute(sql.SQL('DROP INDEX CONCURRENTLY IF EXISTS indexing.{}').format(sql.Identifier(old['name'])))
            conn.execute('DELETE FROM indexing.search_index_jobs WHERE name=%s', (old['name'],))
        for spec in desired:
            inserted = conn.execute('INSERT INTO indexing.search_index_jobs(name,version_id,purpose,definition,state,error) '
                'VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(name) DO NOTHING RETURNING name',
                (spec['name'], spec['version_id'], spec['purpose'], spec['definition'],
                 'queued' if spec['supported'] else 'unsupported', '' if spec['supported'] else 'More than 4,000 dimensions: exact search remains available.')).fetchone()
            if inserted and catalog(conn, spec['name']):
                conn.execute("UPDATE indexing.search_index_jobs SET state='failed',error='An existing index has this name. Administrator review is required.' WHERE name=%s", (spec['name'],))
        for spec in desired:
            job = conn.execute('SELECT * FROM indexing.search_index_jobs WHERE name=%s', (spec['name'],)).fetchone()
            if self.stopping.is_set():
                return False
            if job['state'] in ('failed', 'unsupported'):
                continue
            actual = catalog(conn, spec['name'])
            if actual and actual['valid'] and job['installed_definition'] == actual['definition'] and job['definition'] == spec['definition']:
                conn.execute("UPDATE indexing.search_index_jobs SET state='ready',error='' WHERE name=%s", (spec['name'],))
                continue
            # Do not overwrite an administrator's modification or an unrelated name collision.
            if actual and (actual['valid'] or not job['owned']):
                conn.execute("UPDATE indexing.search_index_jobs SET state='failed',error='An existing index needs review; its definition was not adopted.' WHERE name=%s", (spec['name'],))
                continue
            conn.execute("UPDATE indexing.search_index_jobs SET state='building',owned=true,started_at=now(),updated_at=now(),error='' WHERE name=%s", (spec['name'],))
            try:
                conn.execute("SET lock_timeout='5s'")
                conn.execute("SET statement_timeout=0")
                if actual:
                    conn.execute(sql.SQL('DROP INDEX CONCURRENTLY indexing.{}').format(sql.Identifier(spec['name'])))
                if self.stopping.is_set():
                    return False
                conn.execute(spec['definition'])
                actual = catalog(conn, spec['name'])
                conn.execute("UPDATE indexing.search_index_jobs SET state='ready',installed_definition=%s,updated_at=now() WHERE name=%s",
                             (actual['definition'], spec['name']))
                table = 'index_vectors' if spec['version_id'] else METADATA[spec['name']][1]
                conn.execute(sql.SQL('ANALYZE indexing.{}').format(sql.Identifier(table)))
            except psycopg.Error as error:
                reason = ('Insufficient disk space. Free space and select Retry.' if error.sqlstate == '53100' else
                          f'Index build interrupted or failed (SQLSTATE {error.sqlstate or "unknown"}). Check database logs and select Retry.')
                # Process shutdown and brief lock contention are resumable. Resource
                # exhaustion and other errors require an explicit administrator retry.
                state = 'queued' if error.sqlstate in ('57014', '55P03', '40P01') else 'failed'
                conn.execute("UPDATE indexing.search_index_jobs SET state=%s,error=%s,updated_at=now() WHERE name=%s", (state, reason, spec['name']))
            return True
        return False

    def overview(self):
        with psycopg.connect(self.url, row_factory=dict_row, connect_timeout=3) as conn:
            conn.execute("SET LOCAL statement_timeout='3s'")
            jobs = conn.execute("SELECT j.*,v.role,v.profile,pg_relation_size(c.oid) AS bytes, "
                "p.phase,p.blocks_done,p.blocks_total, i.indisvalid AND i.indisready AND j.installed_definition=pg_get_indexdef(c.oid) AS valid, "
                "CASE WHEN j.state='building' THEN extract(epoch FROM now()-j.started_at)::int END AS elapsed_seconds "
                "FROM indexing.search_index_jobs j LEFT JOIN indexing.index_versions v ON v.id=j.version_id "
                "LEFT JOIN pg_namespace n ON n.nspname='indexing' LEFT JOIN pg_class c ON c.relnamespace=n.oid AND c.relname=j.name "
                "LEFT JOIN pg_index i ON i.indexrelid=c.oid LEFT JOIN pg_stat_progress_create_index p ON p.index_relid=c.oid "
                "ORDER BY j.started_at NULLS LAST,j.name").fetchall()
            timings = conn.execute("SELECT * FROM indexing.search_timings WHERE recorded_at>now()-interval '24 hours' ORDER BY id DESC LIMIT 1000").fetchall()
            exact = conn.execute('SELECT exact_only FROM indexing.search_acceleration_settings').fetchone()['exact_only']
        summaries = {}
        for field in ('embedding_ms', 'database_ms', 'authorization_ms', 'total_ms'):
            values = sorted(t[field] for t in timings if t['succeeded'])
            summaries[field] = {'median': statistics.median(values) if values else None,
                                'p95': values[math.ceil(len(values)*.95)-1] if values else None}
        return dict(jobs=jobs, timings=timings[:20], sample_count=len(timings), succeeded_count=sum(t['succeeded'] for t in timings), summaries=summaries, exact_only=exact)

    def configure(self, exact):
        with psycopg.connect(self.url, connect_timeout=3) as conn:
            conn.execute('UPDATE indexing.search_acceleration_settings SET exact_only=%s', (exact,))

    def retry(self, name):
        with psycopg.connect(self.url, connect_timeout=3) as conn:
            conn.execute("UPDATE indexing.search_index_jobs SET state='queued',error='',updated_at=now() WHERE name=%s AND state='failed'", (name,))


def record_timing(url, values):
    """Best effort, bounded, and content-free; never changes a search outcome."""
    try:
        with psycopg.connect(url, connect_timeout=1) as conn:
            conn.execute("SET LOCAL statement_timeout='200ms'")
            if not conn.execute('SELECT pg_try_advisory_xact_lock(%s)', (TIMING_LOCK,)).fetchone()[0]:
                return
            conn.execute('INSERT INTO indexing.search_timings(request_id,mode,reason,embedding_ms,database_ms,authorization_ms,total_ms,succeeded) '
                         'VALUES (%(request_id)s,%(mode)s,%(reason)s,%(embedding_ms)s,%(database_ms)s,%(authorization_ms)s,%(total_ms)s,%(succeeded)s)', values)
            conn.execute("DELETE FROM indexing.search_timings WHERE recorded_at<now()-interval '24 hours' OR id IN "
                         '(SELECT id FROM indexing.search_timings ORDER BY id DESC OFFSET 1000)')
    except Exception:
        logging.getLogger(__name__).debug('Search timing unavailable')


def enqueue_timing(url, values):
    """A full diagnostic queue drops samples rather than delaying application work."""
    global _writer
    try:
        with _writer_lock:
            if _writer is None or not _writer.is_alive():
                _writer = threading.Thread(target=_write_timings, name='search-timings', daemon=True)
                _writer.start()
        _timings.put_nowait((url, dict(values)))
    except Exception:
        logging.getLogger(__name__).debug('Search timing queue unavailable')


def _write_timings():
    while True:
        url, values = _timings.get()
        try:
            record_timing(url, values)
        finally:
            _timings.task_done()
