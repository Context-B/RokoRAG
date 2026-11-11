# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Bounded, permission-trimmed enumeration independent of embeddings."""
import hashlib
import secrets
from uuid import UUID, uuid4

import psycopg

from app.core.config import settings
from app.services.native_file_service import split_native_path
from shared import search_trace
from shared.document_listing import DocumentListResult, ListedDocument
from shared.document_filters import EXTENSION_SQL

SCAN_LIMIT = 1000


class InvalidListingCursor(ValueError):
    pass


def literal_like(value):
    return value.replace('!', '!!').replace('%', '!%').replace('_', '!_')


class DocumentListingRepository:
    def __init__(self, database_url=None):
        self.database_url = database_url or settings.database_url

    def _connect(self):
        connection = psycopg.connect(self.database_url, connect_timeout=5)
        try:
            connection.execute("SET statement_timeout = '15s'")
        except Exception:
            connection.close()
            raise
        return connection

    def candidates(self, request):
        with self._connect() as connection:
            last = UUID(int=0)
            if request.cursor:
                row = connection.execute(
                    'SELECT last_document_id, name_contains, path_prefix, extensions, collection_ids '
                    'FROM indexing.document_listing_cursors '
                    'WHERE token_hash=%s AND expires_at > now()',
                    (hashlib.sha256(request.cursor.encode()).hexdigest(),)).fetchone()
                if row is None or tuple(row[1:]) != (request.name_contains, request.path_prefix, request.extensions, request.collection_ids):
                    raise InvalidListingCursor('Invalid, expired, or filter-mismatched listing cursor')
                last = row[0]
            clauses = ["v.role='active'", 'f.is_active=true', 'd.id > %s']
            values = [last]
            if request.collection_ids:
                clauses.append('d.folder_id=ANY(%s::uuid[])')
                values.append(request.collection_ids)
            if request.extensions:
                clauses.append(EXTENSION_SQL + ' = ANY(%s::text[])')
                values.append(request.extensions)
            if request.name_contains:
                clauses.append("lower(d.file_name) LIKE %s ESCAPE '!'")
                values.append('%' + literal_like(request.name_contains) + '%')
            if request.path_prefix:
                clauses.append("lower(d.file_path) LIKE %s ESCAPE '!'")
                values.append(literal_like(request.path_prefix) + '/%')
            return connection.execute(
                'SELECT d.id, d.file_name, d.file_path, d.ocr_requested, d.folder_id FROM indexing.documents d '
                'JOIN indexing.index_documents m ON m.document_id=d.id '
                'JOIN indexing.index_versions v ON v.id=m.index_id '
                'JOIN crawl.folders f ON f.id=d.folder_id WHERE ' + ' AND '.join(clauses) +
                ' ORDER BY d.id LIMIT %s', (*values, SCAN_LIMIT + 1)).fetchall()

    def continuation(self, last, request):
        token = secrets.token_urlsafe(32)
        with self._connect() as connection:
            connection.execute('DELETE FROM indexing.document_listing_cursors WHERE expires_at <= now()')
            connection.execute(
                'INSERT INTO indexing.document_listing_cursors '
                '(token_hash, last_document_id, name_contains, path_prefix, extensions, collection_ids) VALUES (%s,%s,%s,%s,%s,%s)',
                (hashlib.sha256(token.encode()).hexdigest(), last, request.name_contains, request.path_prefix, request.extensions, request.collection_ids))
        return token


class DocumentListingService:
    def __init__(self, repository=None):
        self.repository = repository or DocumentListingRepository()

    def list_authorized(self, request, token, authorization):
        from app.services.collection_service import CollectionService
        if request.collection_ids:
            CollectionService(self.repository.database_url).require(request.collection_ids, token, authorization)
        rows = self.repository.candidates(request)
        candidates, positions = [], []
        for index, row in enumerate(rows[:SCAN_LIMIT]):
            if authorization.allow_all_documents:
                candidates.append({})
                positions.append(index)
            else:
                native = split_native_path(row[2])
                if native:
                    candidates.append({'sourceId': native[0], 'path': native[1]})
                    positions.append(index)
        allowed = set()
        if candidates:
            decisions = authorization.authorize(token, candidates)
            if len(decisions) != len(candidates) or any(type(value) is not bool for value in decisions):
                raise RuntimeError('Invalid Native authorization decisions')
            allowed = {index for index, decision in zip(positions, decisions, strict=True) if decision}
        results, examined = [], 0
        for index, row in enumerate(rows[:SCAN_LIMIT]):
            examined = index + 1
            if index in allowed:
                results.append(ListedDocument(document_id=row[0], name=row[1], path=row[2],
                                              ocr_requested=row[3], collection_id=row[4] if len(row)>4 else None))
                if len(results) == request.limit:
                    break
        authorization.validate(token)
        cursor = self.repository.continuation(rows[examined - 1][0], request) if examined < len(rows) else None
        return DocumentListResult(request_id=search_trace.request_id() or uuid4(), results=results,
                                  next_cursor=cursor, subject_verified=True)
