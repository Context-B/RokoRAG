"""Persist file identity, staged chunks and searchable generations in PostgreSQL.

Workers use PersistenceService with their delivery session so generation writes
and publication participate in the worker's transaction.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from contextlib import contextmanager

import psycopg

from app.core.config import settings


@dataclass(slots=True)
class PersistedChunk:
    document_id: UUID
    chunk_id: UUID
    file_path: str
    chunk_index: int


@dataclass(frozen=True, slots=True)
class StoredDocumentIdentity:
    status: str
    file_hash: str | None
    file_size: int | None
    mime_type: str | None
    indexed_source_modified_ns: int | None


@dataclass(frozen=True, slots=True)
class StoredDocumentRecord:
    document_id: UUID
    file_path: str
    status: str
    file_hash: str | None


@dataclass(frozen=True, slots=True)
class VerifiedDocumentMove:
    document_id: UUID
    source_path: str
    destination_path: str
    file_hash: str
    file_size: int
    mime_type: str | None
    source_modified_ns: int


class PersistenceService:
    def __init__(self, database_url: str | None = None, connection=None) -> None:
        self.database_url = database_url or settings.database_url
        self.connection = connection

    @contextmanager
    def _connect(self):
        if self.connection is not None:
            with self.connection.transaction():
                yield self.connection
        else:
            with psycopg.connect(self.database_url) as connection:
                yield connection


    def get_retry_state(self, file_path, folder_id):
        with self._connect() as connection:
            row=connection.execute(
                "SELECT r.message_id,r.source_modified_ns,r.source_size_bytes,"
                "COALESCE(f.sync_retry_policy,'every'),"
                "r.failed_at + make_interval(hours=>COALESCE(f.sync_retry_hours,24)) "
                "FROM indexing.file_retry_state r LEFT JOIN crawl.folders f ON f.id=%s WHERE r.file_path=%s",
                (folder_id,file_path)).fetchone()
        return dict(zip(('message_id','modified_ns','size','policy','retry_after'),row)) if row else None

    def record_retry_failure(self, event):
        with self._connect() as connection:
            connection.execute(
                'INSERT INTO indexing.file_retry_state(file_path,message_id,source_modified_ns,source_size_bytes) '
                'VALUES(%s,%s,%s,%s) ON CONFLICT(file_path) DO UPDATE SET '
                'message_id=excluded.message_id,source_modified_ns=excluded.source_modified_ns,'
                'source_size_bytes=excluded.source_size_bytes,failed_at=now()',
                (event['file_path'],event.get('message_id'),event.get('source_modified_ns'),event.get('source_size_bytes')))

    def clear_retry_failure(self, file_path):
        with self._connect() as connection:
            connection.execute('DELETE FROM indexing.file_retry_state WHERE file_path=%s',(file_path,))

    def get_document_identity(self, file_path: str) -> StoredDocumentIdentity | None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT status, file_hash, file_size, mime_type, indexed_source_modified_ns
                    FROM indexing.documents
                    WHERE file_path = %s
                    """,
                    (file_path,),
                )
                row = cursor.fetchone()
        if row is None:
            return None
        return StoredDocumentIdentity(
            status=str(row[0]),
            file_hash=row[1],
            file_size=row[2],
            mime_type=row[3],
            indexed_source_modified_ns=row[4],
        )

    def list_document_paths(self) -> list[str]:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT file_path FROM indexing.documents ORDER BY file_path")
                return [str(row[0]) for row in cursor.fetchall()]

    def list_document_records(self) -> list[StoredDocumentRecord]:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, file_path, status, file_hash
                    FROM indexing.documents
                    ORDER BY file_path
                    """
                )
                return [
                    StoredDocumentRecord(
                        document_id=row[0],
                        file_path=str(row[1]),
                        status=str(row[2]),
                        file_hash=row[3],
                    )
                    for row in cursor.fetchall()
                ]

    def remap_verified_documents(
        self,
        moves: list[VerifiedDocumentMove],
        move_token: UUID,
    ) -> int:
        if not moves:
            return 0
        destination_paths = [move.destination_path for move in moves]
        moving_ids = [move.document_id for move in moves]
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT file_path
                    FROM indexing.documents
                    WHERE file_path = ANY(%s) AND NOT (id = ANY(%s))
                    """,
                    (destination_paths, moving_ids),
                )
                conflicts = [str(row[0]) for row in cursor.fetchall()]
                if conflicts:
                    raise RuntimeError(
                        f"Move destinations already exist in the index: {conflicts[:5]}"
                    )

                for move in moves:
                    temporary_path = f"/__vfi_move__/{move_token}/{move.document_id}"
                    cursor.execute(
                        """
                        UPDATE indexing.documents
                        SET file_path = %s, updated_at = now()
                        WHERE id = %s AND file_path = %s
                        """,
                        (temporary_path, move.document_id, move.source_path),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError(
                            f"Indexed move source changed concurrently: {move.source_path}"
                        )

                for move in moves:
                    cursor.execute(
                        """
                        UPDATE indexing.documents
                        SET file_path = %s,
                            file_name = %s,
                            file_hash = %s,
                            file_size = %s,
                            mime_type = %s,
                            source_modified_ns = %s,
                            indexed_source_modified_ns = %s,
                            last_seen_at = now(),
                            updated_at = now()
                        WHERE id = %s
                        """,
                        (
                            move.destination_path,
                            Path(move.destination_path).name,
                            move.file_hash,
                            move.file_size,
                            move.mime_type,
                            move.source_modified_ns,
                            move.source_modified_ns,
                            move.document_id,
                        ),
                    )
        return len(moves)

    def refresh_document_identity(
        self,
        file_path: str,
        file_hash: str,
        file_size: int,
        mime_type: str | None,
        source_modified_ns: int,
        folder_id: UUID | str | None = None,
    ) -> None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE indexing.documents
                    SET file_hash = %s,
                        file_size = %s,
                        mime_type = %s,
                        source_modified_ns = %s,
                        indexed_source_modified_ns = %s,
                        folder_id = COALESCE(%s, folder_id),
                        last_seen_at = now(),
                        updated_at = now()
                    WHERE file_path = %s AND status = 'indexed'
                    """,
                    (
                        file_hash,
                        file_size,
                        mime_type,
                        source_modified_ns,
                        source_modified_ns,
                        folder_id,
                        file_path,
                    ),
                )

    def preparation_current(self, file_path, preparation_id):
        with self._connect() as connection:
            row = connection.execute('SELECT preparation_id FROM indexing.documents WHERE file_path=%s',
                                     (file_path,)).fetchone()
        return bool(row and row[0] == preparation_id)

    def preparation_stale(self, file_path, preparation_id):
        with self._connect() as connection:
            row = connection.execute('SELECT status,preparation_id FROM indexing.documents WHERE file_path=%s',
                                     (file_path,)).fetchone()
        # Only bypass unchanged detection on completed generations. Failed or
        # partial attempts must keep the existing cooldown/manual retry policy.
        return bool(row and row[0] == 'indexed' and row[1] != preparation_id)

    def begin_embedding_generation(
        self,
        file_path: str,
        generation_id: UUID,
        source_modified_ns: int | None,
        folder_id: UUID | str | None = None,
    ) -> None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO indexing.documents (
                        file_path, file_name, status, last_seen_at,
                        source_modified_ns, folder_id, embedding_generation_id,
                        expected_chunk_count
                    )
                    VALUES (%s, %s, 'embedding_pending', now(), %s, %s, %s, NULL)
                    ON CONFLICT (file_path) DO UPDATE SET
                        file_name = EXCLUDED.file_name,
                        status = 'embedding_pending',
                        last_seen_at = now(),
                        source_modified_ns = EXCLUDED.source_modified_ns,
                        folder_id = COALESCE(EXCLUDED.folder_id, indexing.documents.folder_id),
                        embedding_generation_id = EXCLUDED.embedding_generation_id,
                        expected_chunk_count = EXCLUDED.expected_chunk_count,
                        updated_at = now()
                    """,
                    (
                        file_path,
                        Path(file_path).name,
                        source_modified_ns,
                        folder_id,
                        generation_id,
                    ),
                )

    def persist_generation_chunk(
        self,
        file_path: str,
        generation_id: UUID,
        chunk_index: int,
        chunk_text: str,
        embedding: list[float],
        embedding_space: str | None = None,
    ) -> PersistedChunk | None:
        vector = "[" + ",".join(str(value) for value in embedding) + "]"
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id
                    FROM indexing.documents
                    WHERE file_path = %s AND embedding_generation_id = %s AND status = 'embedding_pending'
                    FOR UPDATE
                    """,
                    (file_path, generation_id),
                )
                document_row = cursor.fetchone()
                if document_row is None:
                    return None

                document_id = document_row[0]
                cursor.execute(
                    """
                    INSERT INTO indexing.document_chunks (
                        document_id, chunk_index, chunk_text, embedding,
                        embedding_generation_id, embedding_space
                    )
                    VALUES (%s, %s, %s, %s::vector, %s, %s)
                    ON CONFLICT (document_id, chunk_index) DO UPDATE SET
                        chunk_text = EXCLUDED.chunk_text,
                        embedding = EXCLUDED.embedding,
                        embedding_generation_id = EXCLUDED.embedding_generation_id,
                        embedding_space = EXCLUDED.embedding_space
                    RETURNING id
                    """,
                    (document_id, chunk_index, chunk_text, vector, generation_id, embedding_space),
                )
                chunk_id = cursor.fetchone()[0]
        return PersistedChunk(
            document_id=document_id,
            chunk_id=chunk_id,
            file_path=file_path,
            chunk_index=chunk_index,
        )

    def finish_generation(self, request, *, interrupted=False):
        event = request["event"]
        generation = UUID(request["generation_id"])
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id,status FROM indexing.documents WHERE file_path=%s AND embedding_generation_id=%s FOR UPDATE",
                (event["file_path"], generation)).fetchone()
            if row is None:
                return {"status": "skipped", "file_path": event["file_path"]}
            count = connection.execute(
                "SELECT count(*) FROM indexing.document_chunks WHERE document_id=%s AND embedding_generation_id=%s",
                (row[0], generation)).fetchone()[0]
            failed = interrupted or bool(request.get("error")) or count != request.get("chunk_count")
            status = "partial" if failed else "indexed"
            connection.execute(
                "UPDATE indexing.documents SET status=%s, expected_chunk_count=%s, "
                "indexed_source_modified_ns=CASE WHEN %s THEN indexed_source_modified_ns ELSE %s END, "
                "file_hash=CASE WHEN %s THEN file_hash ELSE %s END, file_size=%s, mime_type=%s, "
                "preparation_id=CASE WHEN %s THEN preparation_id ELSE %s END, "
                "ocr_requested=CASE WHEN %s THEN ocr_requested ELSE %s END, "
                "processed_at=now(),updated_at=now() WHERE id=%s",
                (status, request.get("chunk_count"), failed, event.get("source_modified_ns"),
                 failed, event.get("file_hash"), event.get("source_size_bytes"), event.get("mime_type"),
                 failed, request.get('preparation_id'), failed, request.get('ocr_requested'), row[0]))
            if not failed:
                from app.services.index_version_service import publish_file_generation
                profile = request.get('profile')
                if profile is None:
                    from app.services.pipeline_steps import _resolve_embedding_profile
                    from app.services.embedding_preparation import resolve_preparation
                    profile = resolve_preparation(_resolve_embedding_profile())
                publish_file_generation(connection, row[0], generation, profile, request.get('legacy_profile'))
                connection.execute(
                    "DELETE FROM indexing.document_chunks WHERE document_id=%s AND embedding_generation_id IS DISTINCT FROM %s",
                    (row[0], generation))
        result = {"status": "failed" if failed else "indexed", "chunks": count, "file_path": event["file_path"]}
        if failed:
            result["error"] = request.get("error") or "Processing interrupted; completed chunks remain searchable."
        return result

    def delete_document(self, file_path: str) -> None:
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute('DELETE FROM indexing.embedding_rebuild_deferred WHERE file_path=%s', (file_path,))
                cursor.execute("DELETE FROM indexing.documents WHERE file_path = %s", (file_path,))
