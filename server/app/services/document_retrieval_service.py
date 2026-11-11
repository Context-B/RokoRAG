# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Read current-generation indexed text after Native authorization."""
import hashlib
import secrets
from uuid import uuid4

from app.services.document_listing_service import DocumentListingRepository
from app.services.native_file_service import split_native_path
from shared import search_trace
from shared.document_retrieval import DocumentGetResult, DocumentSegment


class DocumentUnavailable(Exception):
    pass


class InvalidDocumentCursor(Exception):
    pass


class DocumentChanged(Exception):
    pass


class DocumentRetrievalRepository(DocumentListingRepository):
    def document(self, identifier):
        with self._connect() as connection:
            return connection.execute(
                'SELECT d.id,d.file_name,d.file_path,m.generation_id,d.folder_id,d.ocr_requested '
                'FROM indexing.documents d JOIN crawl.folders f ON f.id=d.folder_id '
                'JOIN indexing.index_documents m ON m.document_id=d.id '
                'JOIN indexing.index_versions v ON v.id=m.index_id '
                "WHERE d.id=%s AND v.role='active' AND f.is_active=true ", (identifier,)).fetchone()

    def position(self, request, generation):
        if request.cursor is None:
            return 0, 0
        with self._connect() as connection:
            row = connection.execute(
                'SELECT document_id,generation_id,chunk_index,char_offset '
                'FROM indexing.document_retrieval_cursors WHERE token_hash=%s AND expires_at>now()',
                (hashlib.sha256(request.cursor.encode()).hexdigest(),)).fetchone()
        if row is None or row[0] != request.document_id:
            raise InvalidDocumentCursor()
        if row[1] != generation:
            raise DocumentChanged()
        return row[2], row[3]

    def chunks(self, document, position, max_chars):
        index, offset = position
        with self._connect() as connection:
            # Bound both row count and text fetched, even for unusually large chunks.
            return connection.execute(
                'SELECT c.id,t.chunk_index,char_length(t.chunk_text), '
                'substring(t.chunk_text FROM (CASE WHEN t.chunk_index=%s THEN %s ELSE 0 END)+1 FOR %s) '
                'FROM indexing.index_vectors c JOIN indexing.index_text_chunks t ON t.document_id=c.document_id '
                'AND t.generation_id=c.generation_id AND t.chunk_index=c.chunk_index '
                'JOIN indexing.index_versions v ON v.id=c.index_id '
                "WHERE v.role='active' AND t.document_id=%s AND t.generation_id=%s "
                "AND t.chunk_index >= %s AND t.chunk_text<>'' ORDER BY t.chunk_index LIMIT 101",
                (index, offset, max_chars, document[0], document[3], index)).fetchall()

    def continuation(self, document, position):
        token = secrets.token_urlsafe(32)
        with self._connect() as connection:
            connection.execute('DELETE FROM indexing.document_retrieval_cursors WHERE expires_at<=now()')
            connection.execute(
                'INSERT INTO indexing.document_retrieval_cursors '
                '(token_hash,document_id,generation_id,chunk_index,char_offset) VALUES (%s,%s,%s,%s,%s)',
                (hashlib.sha256(token.encode()).hexdigest(), document[0], document[3], *position))
        return token


class DocumentRetrievalService:
    def __init__(self, repository=None):
        self.repository = repository or DocumentRetrievalRepository()

    def get_authorized(self, request, token, authorization):
        authorization.trace_files = False
        document = self.repository.document(request.document_id)
        if document is None:
            raise DocumentUnavailable()
        if authorization.allow_all_documents:
            files = [{}]
        else:
            try:
                native = split_native_path(document[2])
            except ValueError:
                native = None
            if native is None:
                raise DocumentUnavailable()
            files = [{'sourceId': native[0], 'path': native[1]}]
        decisions = authorization.authorize(token, files)
        if len(decisions) != 1 or type(decisions[0]) is not bool:
            raise RuntimeError('Invalid Native authorization decisions')
        if not decisions[0]:
            raise DocumentUnavailable()
        position = self.repository.position(request, document[3])
        rows = self.repository.chunks(document, position, request.max_chars)
        segments, remaining, next_position = [], request.max_chars, None
        for identifier, index, length, text in rows:
            offset = position[1] if index == position[0] else 0
            if remaining == 0 or len(segments) == 100:
                next_position = (index, offset)
                break
            excerpt = text[:remaining]
            if excerpt:
                segments.append(DocumentSegment(chunk_id=identifier, chunk_index=index, offset=offset, text=excerpt))
                remaining -= len(excerpt)
            if offset + len(excerpt) < length:
                next_position = (index, offset + len(excerpt))
                break
        authorization.validate(token)
        if self.repository.document(request.document_id) != document:
            raise DocumentChanged()
        cursor = self.repository.continuation(document, next_position) if next_position else None
        return DocumentGetResult(request_id=search_trace.request_id() or uuid4(), document_id=document[0],
                                 name=document[1], path=document[2], ocr_requested=document[5], segments=segments,
                                 next_cursor=cursor, subject_verified=True)
