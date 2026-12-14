"""Versioned search indexes. All mutations serialize with file indexing."""
import json
import math
import os
import shutil
from uuid import uuid4

import psycopg

from app.core.config import settings
from app.services.embedding_preparation import resolve_preparation
from shared.embedding_space import embedding_space

INDEXING_GATE = 784112309451


class IndexVersionError(RuntimeError):
    pass


def validate_profile(profile):
    resolved = resolve_preparation({key: profile.get(key) for key in
        ('route_type', 'model_reference', 'vector_dimensions', 'embedding_batch_size', 'chunk_chars')}
        | {'chunk_target_tokens': profile.get('chunk_target_tokens', 400)})
    if profile.get('generation_preparation_id') and resolved['generation_preparation_id'] != profile['generation_preparation_id']:
        raise IndexVersionError('The model configuration changed. Replace this operation with the current configuration.')
    return resolved


def save_active_profile(conn, profile):
    name = 'default-local-fastembed' if profile['route_type'] == 'local_fastembed' else 'default-cloud-bifrost'
    conn.execute('UPDATE ai.embedding_profiles SET is_default=false,updated_at=now() WHERE is_default')
    conn.execute('INSERT INTO ai.embedding_profiles '
        '(profile_name,route_type,bifrost_model_id,fastembed_model_name,vector_dimensions,'
        'embedding_batch_size,chunk_chars,chunk_target_tokens,is_default,is_active) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,true,true) ON CONFLICT (profile_name) DO UPDATE SET '
        'route_type=EXCLUDED.route_type,bifrost_model_id=EXCLUDED.bifrost_model_id,'
        'fastembed_model_name=EXCLUDED.fastembed_model_name,vector_dimensions=EXCLUDED.vector_dimensions,'
        'embedding_batch_size=EXCLUDED.embedding_batch_size,chunk_chars=EXCLUDED.chunk_chars,'
        'chunk_target_tokens=EXCLUDED.chunk_target_tokens,is_default=true,is_active=true,updated_at=now()',
        (name,profile['route_type'],profile['model_reference'] if profile['route_type']=='cloud_bifrost' else None,
         profile['model_reference'] if profile['route_type']=='local_fastembed' else None,
         profile['vector_dimensions'],profile['embedding_batch_size'],profile.get('chunk_chars'),profile.get('chunk_target_tokens',400)))


def write_chunk(conn, index_id, document_id, generation, position, text, vector):
    profile = conn.execute('SELECT profile FROM indexing.index_versions WHERE id=%s',(index_id,)).fetchone()[0]
    conn.execute('INSERT INTO indexing.index_text_chunks(document_id,generation_id,chunk_index,chunk_text) VALUES (%s,%s,%s,%s) '
        'ON CONFLICT (document_id,generation_id,chunk_index) DO NOTHING',
        (document_id,generation,position,text))
    conn.execute('INSERT INTO indexing.index_vectors '
        '(index_id,document_id,generation_id,chunk_index,embedding,embedding_space) VALUES (%s,%s,%s,%s,%s::vector,%s)',
        (index_id,document_id,generation,position,vector if isinstance(vector,str) else json.dumps(vector),embedding_space(profile)))


def finish_document(conn, index_id, document_id, generation):
    conn.execute('INSERT INTO indexing.index_documents VALUES (%s,%s,%s) '
        'ON CONFLICT(index_id,document_id) DO UPDATE SET generation_id=EXCLUDED.generation_id',
        (index_id,document_id,generation))
    conn.execute('DELETE FROM indexing.index_vectors WHERE index_id=%s AND document_id=%s AND generation_id<>%s',
                 (index_id,document_id,generation))


def legacy_publication_profile(conn, resolved=None):
    """Resolve a populated legacy index's provider metadata before acquiring the corpus write lock.

    Return its stored and resolved profiles as a pair, or an empty pair for modern/empty indexes.
    Resolution can contact the embedding service.
    """
    row = conn.execute("SELECT profile FROM indexing.index_versions v WHERE role='active' "
                       "AND profile->>'generation_preparation_id' IS NULL AND EXISTS "
                       "(SELECT 1 FROM indexing.index_documents d WHERE d.index_id=v.id)").fetchone()
    if not row:
        return None, None
    # Publication compares embedding spaces. The same provider/model uses the
    # already resolved document format regardless of batching or chunk length.
    if resolved and all(row[0].get(k) == resolved.get(k) for k in ('route_type', 'model_reference', 'vector_dimensions')):
        return row[0], resolved
    return row[0], validate_profile(row[0])


def publish_file_generation(conn, document_id, generation, profile, legacy=None):
    """Publish staged vectors and membership together, checking any pre-resolved legacy profile against the locked row."""
    row = conn.execute("SELECT id,profile FROM indexing.index_versions WHERE role='active' FOR UPDATE").fetchone()
    if row is None:
        index_id = uuid4()
        conn.execute("INSERT INTO indexing.index_versions(id,role,profile,activated_at) VALUES (%s,'active',%s::jsonb,now())",
                     (index_id,json.dumps(profile)))
    else:
        index_id, saved = row
        populated = conn.execute('SELECT EXISTS(SELECT 1 FROM indexing.index_documents WHERE index_id=%s)',(index_id,)).fetchone()[0]
        comparable = saved
        if populated and not saved.get('generation_preparation_id'):
            if legacy is None:
                comparable = validate_profile(saved)
            elif saved == legacy[0]:
                comparable = legacy[1]
            else:
                raise IndexVersionError('Legacy index configuration changed during file publication.')
        if populated and embedding_space(comparable) != embedding_space(profile):
            raise IndexVersionError('The searchable model changed while this file was indexing.')
        # The initial migration has no external-provider preparation metadata.
        if not saved.get('generation_preparation_id') or not conn.execute(
                'SELECT EXISTS(SELECT 1 FROM indexing.index_documents WHERE index_id=%s)',(index_id,)).fetchone()[0]:
            conn.execute('UPDATE indexing.index_versions SET profile=%s::jsonb WHERE id=%s',(json.dumps(profile),index_id))
    conn.execute('INSERT INTO indexing.index_text_chunks(document_id,generation_id,chunk_index,chunk_text) '
        'SELECT document_id,embedding_generation_id,chunk_index,chunk_text FROM indexing.document_chunks '
        'WHERE document_id=%s AND embedding_generation_id=%s ON CONFLICT DO NOTHING',(document_id,generation))
    conn.execute('INSERT INTO indexing.index_vectors(index_id,document_id,generation_id,chunk_index,embedding,embedding_space) '
        'SELECT %s,document_id,embedding_generation_id,chunk_index,embedding,embedding_space FROM indexing.document_chunks '
        'WHERE document_id=%s AND embedding_generation_id=%s AND embedding IS NOT NULL ON CONFLICT DO NOTHING',
        (index_id,document_id,generation))
    finish_document(conn,index_id,document_id,generation)
    conn.execute('UPDATE indexing.document_chunks SET embedding=NULL WHERE document_id=%s AND embedding_generation_id=%s',
                 (document_id,generation))


class IndexVersionService:
    def __init__(self, database_url=None):
        self.database_url = database_url or settings.database_url

    def overview(self):
        with psycopg.connect(self.database_url, connect_timeout=3) as conn:
            rows = conn.execute('SELECT v.id,v.role,v.profile,COALESCE(v.retired_at,v.created_at),v.expires_at,count(d.document_id) '
                'FROM indexing.index_versions v LEFT JOIN indexing.index_documents d ON d.index_id=v.id '
                'GROUP BY v.id ORDER BY v.created_at').fetchall()
            days = conn.execute('SELECT days FROM indexing.index_retention').fetchone()[0]
        return {'retention_days': days, 'versions': [dict(zip(
            ('id','role','profile','created_at','expires_at','documents'),row)) for row in rows]}

    def retention(self, days):
        if type(days) is not int or not 1 <= days <= 365:
            raise IndexVersionError('Retention must be between 1 and 365 days.')
        with psycopg.connect(self.database_url, connect_timeout=3) as conn:
            conn.execute('SELECT pg_advisory_xact_lock(%s)',(INDEXING_GATE,))
            conn.execute('UPDATE indexing.index_retention SET days=%s',(days,))
            conn.execute("UPDATE indexing.index_versions SET expires_at=r.last_switch_at+make_interval(days=>r.days) "
                         "FROM indexing.index_retention r WHERE role='prior'")

    def delete_prior(self, index_id):
        with psycopg.connect(self.database_url, connect_timeout=3) as conn:
            conn.execute('SELECT pg_advisory_xact_lock(%s)',(INDEXING_GATE,))
            deleted = conn.execute("DELETE FROM indexing.index_versions WHERE id=%s AND role='prior' RETURNING id",
                                   (index_id,)).fetchone()
            if not deleted:
                raise IndexVersionError('This prior index is no longer available.')

    def cleanup(self):
        with psycopg.connect(self.database_url, connect_timeout=3) as conn:
            conn.execute('SELECT pg_advisory_xact_lock(%s)',(INDEXING_GATE,))
            return conn.execute("DELETE FROM indexing.index_versions WHERE role='prior' AND expires_at<=now()").rowcount

    @staticmethod
    def activate(conn, index_id):
        # Caller owns INDEXING_GATE and has validated the frozen target.
        row = conn.execute("SELECT profile FROM indexing.index_versions WHERE id=%s AND role='building' FOR UPDATE",
                           (index_id,)).fetchone()
        if not row:
            raise IndexVersionError('The replacement index is no longer available.')
        prior = conn.execute("SELECT id FROM indexing.index_versions WHERE role='prior'").fetchone()
        if prior:
            conn.execute("DELETE FROM indexing.index_versions WHERE role='active'")
        else:
            conn.execute("UPDATE indexing.index_versions SET role='prior',retired_at=now() WHERE role='active'")
        conn.execute('UPDATE indexing.index_retention SET last_switch_at=now()')
        conn.execute("UPDATE indexing.index_versions SET expires_at=now()+make_interval(days=>r.days) "
                     "FROM indexing.index_retention r WHERE role='prior'")
        conn.execute("UPDATE indexing.index_versions SET role='active',activated_at=now(),expires_at=NULL WHERE id=%s",(index_id,))
        save_active_profile(conn,row[0])
        conn.execute('UPDATE indexing.documents d SET preparation_id=%s FROM indexing.index_documents m '
                     'WHERE m.index_id=%s AND m.document_id=d.id',
                     (row[0].get('generation_preparation_id'),index_id))

    def restore(self, index_id):
        with psycopg.connect(self.database_url, connect_timeout=3) as conn:
            conn.execute('SELECT pg_advisory_xact_lock(%s)',(INDEXING_GATE,))
            row = conn.execute("SELECT profile FROM indexing.index_versions WHERE id=%s AND role='prior' FOR UPDATE",(index_id,)).fetchone()
            if not row:
                raise IndexVersionError('This prior index is no longer available.')
            profile = validate_profile(row[0])
            spaces = conn.execute('SELECT DISTINCT embedding_space FROM indexing.index_vectors WHERE index_id=%s',
                                  (index_id,)).fetchall()
            if spaces and not any(s[0] == embedding_space(profile) for s in spaces):
                raise IndexVersionError('The prior deployment no longer matches its retained vectors. Restore its original model configuration first.')
            # Exercise the query path, not just cached metadata, before discarding current work.
            from app.services.search_service import query_vector
            query_vector('Index rollback availability check', profile)
            conn.execute("UPDATE indexing.embedding_rebuild_jobs SET status='cancelled',completed_at=now() "
                         "WHERE status<>'cancelled' AND (NOT activated OR index_id<>(%s))",(index_id,))
            conn.execute('DELETE FROM indexing.index_versions WHERE id<>%s',(index_id,))
            conn.execute("UPDATE indexing.index_versions SET role='active',profile=%s::jsonb,expires_at=NULL,activated_at=now() WHERE id=%s",
                         (json.dumps(profile),index_id))
            save_active_profile(conn,profile)
            # Next source reconciliation must not mistake newer identity metadata for this snapshot.
            conn.execute('UPDATE indexing.documents SET preparation_id=NULL')

    def estimate(self, profile, operation='reindex'):
        with psycopg.connect(self.database_url, connect_timeout=3) as conn:
            row = conn.execute('SELECT count(*),COALESCE(sum(octet_length(t.chunk_text)),0),'
                'COALESCE(max((v.profile->>\'chunk_target_tokens\')::int),400) '
                "FROM indexing.index_versions v JOIN indexing.index_documents d ON d.index_id=v.id "
                'JOIN indexing.index_text_chunks t ON t.document_id=d.document_id AND t.generation_id=d.generation_id '
                "WHERE v.role='active'").fetchone()
        count,text_bytes,old_target = row
        factor = max(1, math.ceil(old_target / profile.get('chunk_target_tokens',400)))
        estimated = math.ceil(1.5 * (text_bytes * factor + count * factor * (4*profile['vector_dimensions'] + 256)))
        # An operator may mount the actual database filesystem for a read-only capacity probe.
        # Never assume the Console filesystem or a remote DB's mount is equivalent.
        storage_mount = os.environ.get('POSTGRES_STORAGE_PROBE_PATH')
        free = None
        if storage_mount and os.path.ismount(storage_mount):
            try:
                free = shutil.disk_usage(storage_mount).free
            except OSError:
                pass
        return {'estimated_bytes':estimated,'free_bytes':free,'insufficient':free is not None and free<estimated,
                'operation':operation, 'uncertain':operation=='full'}
