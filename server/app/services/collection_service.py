"""Discover watched directories using the connector's Native identity."""
import hashlib
import secrets
from uuid import UUID
import psycopg
from app.core.config import settings
from shared.collections import Collection, CollectionListResult


class CollectionUnavailable(ValueError):
    def __init__(self):
        super().__init__('One or more requested collections are unavailable')


class InvalidCollectionCursor(ValueError):
    pass


class CollectionService:
    def __init__(self, database_url=None):
        self.database_url = database_url or settings.database_url

    def connect(self):
        conn = psycopg.connect(self.database_url, connect_timeout=5)
        try:
            conn.execute("SET statement_timeout='15s'")
        except Exception:
            conn.close()
            raise
        return conn

    def rows(self, conn, ids=None, last=None):
        clauses = ['f.is_active', 's.is_active', 's.desired_active', "s.source_type='native_agent'", 'f.relative_path IS NOT NULL']
        values = []
        if ids is not None:
            clauses.append('f.id=ANY(%s::uuid[])')
            values.append(ids)
        if last is not None:
            clauses.append('f.id>%s')
            values.append(last)
        return conn.execute('SELECT f.id,f.source_id,f.relative_path,s.display_name '
            'FROM crawl.folders f JOIN crawl.storage_sources s ON s.id=f.source_id WHERE '
            + ' AND '.join(clauses) + ' ORDER BY f.id LIMIT 1001', values).fetchall()

    @staticmethod
    def decisions(rows, token, authorization):
        if not rows:
            return []
        previous = authorization.trace_files
        authorization.trace_files = False
        try:
            decisions = authorization.authorize(token, [{'sourceId': str(r[1]), 'path': r[2]} for r in rows])
        finally:
            authorization.trace_files = previous
        if len(decisions) != len(rows) or any(type(d) is not bool for d in decisions):
            raise RuntimeError('Invalid Native collection authorization decisions')
        return decisions

    def require(self, ids, token, authorization):
        if not ids:
            return
        with self.connect() as conn:
            rows = self.rows(conn, ids=ids)
        decisions = self.decisions(rows, token, authorization)
        if len(rows) != len(ids) or not all(decisions):
            raise CollectionUnavailable()

    def list_authorized(self, request, token, authorization):
        name_filter = request.name_contains.lower()
        with self.connect() as conn:
            last = UUID(int=0)
            if request.cursor:
                saved = conn.execute('SELECT last_collection_id,name_contains FROM indexing.collection_listing_cursors '
                    'WHERE token_hash=%s AND expires_at>now()', (hashlib.sha256(request.cursor.encode()).hexdigest(),)).fetchone()
                if saved is None or saved[1] != name_filter:
                    raise InvalidCollectionCursor('Invalid, expired, or filter-mismatched collection cursor')
                last = saved[0]
            rows = self.rows(conn, last=last)
            checked = rows[:1000]
            decisions = self.decisions(checked, token, authorization)
            results, examined = [], 0
            for row, allowed in zip(checked, decisions, strict=True):
                examined += 1
                name = row[3] if row[2] in ('', '.') else row[2].replace('\\', '/').rstrip('/').rsplit('/', 1)[-1]
                if allowed and name_filter in name.lower():
                    results.append(Collection(collection_id=row[0], name=name))
                    if len(results) == request.limit:
                        break
            authorization.validate(token)
            cursor = None
            conn.execute('DELETE FROM indexing.collection_listing_cursors WHERE expires_at<=now()')
            if examined < len(rows):
                cursor = secrets.token_urlsafe(32)
                conn.execute('INSERT INTO indexing.collection_listing_cursors(token_hash,last_collection_id,name_contains) VALUES(%s,%s,%s)',
                    (hashlib.sha256(cursor.encode()).hexdigest(), rows[examined-1][0], name_filter))
        return CollectionListResult(results=results, next_cursor=cursor)
