# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
from dataclasses import dataclass

import psycopg

from console.services.litellm_model_service import LiteLlmModel
from shared.embedding_defaults import (
    DEFAULT_LOCAL_EMBEDDING_BATCH_SIZE, DEFAULT_CLOUD_EMBEDDING_BATCH_SIZE,
)


DEFAULT_CLOUD_PROFILE = "default-cloud-litellm"
DEFAULT_LOCAL_PROFILE = "default-local-fastembed"
MAX_EMBEDDING_BATCH_SIZE = 256


class EmbeddingProfileError(RuntimeError):
    """Raised when embedding profile persistence fails."""


@dataclass(slots=True)
class CloudEmbeddingSelection:
    model_id: str
    model_name: str
    vector_dimensions: int
    embedding_batch_size: int = DEFAULT_CLOUD_EMBEDDING_BATCH_SIZE
    chunk_chars: int | None = None
    chunk_target_tokens: int = 400


@dataclass(slots=True)
class LocalEmbeddingSelection:
    model_name: str
    vector_dimensions: int
    embedding_batch_size: int = DEFAULT_LOCAL_EMBEDDING_BATCH_SIZE
    chunk_target_tokens: int = 400


class EmbeddingProfileService:
    def __init__(self, database_url: str, *, audit_context=None) -> None:
        self.database_url = database_url
        self.audit_context = audit_context

    @classmethod
    def from_environment(cls, *, audit_context=None) -> EmbeddingProfileService:
        return cls(os.environ["DATABASE_URL"], audit_context=audit_context)

    def get_cloud_selection(self) -> CloudEmbeddingSelection | None:
        query = """
            SELECT litellm_model_id, vector_dimensions, embedding_batch_size, chunk_chars, chunk_target_tokens
            FROM ai.embedding_profiles
            WHERE profile_name = %s
              AND route_type = 'cloud_litellm'
              AND is_active
            LIMIT 1
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(query, (DEFAULT_CLOUD_PROFILE,))
                    row = cursor.fetchone()
        except psycopg.Error as error:
            raise EmbeddingProfileError("Unable to load the cloud embedding selection.") from error

        if row is None:
            return None
        return CloudEmbeddingSelection(
            model_id=str(row[0]),
            model_name="",
            vector_dimensions=int(row[1]),
            embedding_batch_size=int(row[2]),
            chunk_chars=row[3], chunk_target_tokens=row[4],
        )

    def get_local_selection(self) -> LocalEmbeddingSelection | None:
        query = """
            SELECT fastembed_model_name, vector_dimensions, embedding_batch_size, chunk_target_tokens
            FROM ai.embedding_profiles
            WHERE profile_name = %s
              AND route_type = 'local_fastembed'
              AND is_active
            LIMIT 1
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(query, (DEFAULT_LOCAL_PROFILE,))
                    row = cursor.fetchone()
        except psycopg.Error as error:
            raise EmbeddingProfileError("Unable to load the local embedding selection.") from error

        if row is None:
            return None
        return LocalEmbeddingSelection(model_name=str(row[0]), vector_dimensions=int(row[1]),
                                       embedding_batch_size=int(row[2]), chunk_target_tokens=row[3])

    def get_active_route(self) -> str | None:
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT route_type FROM ai.embedding_profiles "
                        "WHERE is_default AND is_active LIMIT 1"
                    )
                    row = cursor.fetchone()
        except psycopg.Error as error:
            raise EmbeddingProfileError("Unable to load the active embedding route.") from error
        return str(row[0]) if row else None

    def count_indexed_documents(self) -> int:
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT count(*) FROM indexing.documents d WHERE status='indexed' OR EXISTS (SELECT 1 FROM indexing.index_documents m JOIN indexing.index_versions v ON v.id=m.index_id WHERE m.document_id=d.id AND v.role='active')"
                    )
                    row = cursor.fetchone()
        except psycopg.Error as error:
            raise EmbeddingProfileError(
                "Unable to count documents affected by the embedding-model change."
            ) from error
        return int(row[0]) if row else 0

    def get_model_usage(self, model_id: str) -> list[str]:
        query = """
            SELECT profile_name
            FROM ai.embedding_profiles
            WHERE litellm_model_id = %s
            ORDER BY profile_name
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(query, (model_id,))
                    usage = [str(row[0]) for row in cursor.fetchall()]
                    cursor.execute("SELECT to_regclass('indexing.embedding_rebuild_jobs')")
                    if cursor.fetchone()[0] is not None:
                        cursor.execute("SELECT 1 FROM indexing.embedding_rebuild_jobs WHERE "
                            "status IN ('queued','running','failed','paused','review') AND "
                            "target_profile->>'route_type'='cloud_litellm' AND "
                            "target_profile->>'model_reference'=%s LIMIT 1", (model_id,))
                        if cursor.fetchone():
                            usage.append('pending embedding rebuild')
                    return usage
        except psycopg.Error as error:
            raise EmbeddingProfileError("Unable to check whether the model is in use.") from error

    def get_used_model_ids(self) -> set[str]:
        query = """
            SELECT DISTINCT litellm_model_id
            FROM ai.embedding_profiles
            WHERE litellm_model_id IS NOT NULL
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(query)
                    return {str(row[0]) for row in cursor.fetchall()}
        except psycopg.Error as error:
            raise EmbeddingProfileError("Unable to load model usage.") from error

    def get_fastembed_usage(self, model_name: str) -> list[str]:
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT profile_name FROM ai.embedding_profiles "
                        "WHERE fastembed_model_name = %s ORDER BY profile_name",
                        (model_name,),
                    )
                    usage = [str(row[0]) for row in cursor.fetchall()]
                    cursor.execute("SELECT to_regclass('indexing.embedding_rebuild_jobs')")
                    if cursor.fetchone()[0] is not None:
                        cursor.execute("SELECT 1 FROM indexing.embedding_rebuild_jobs WHERE "
                            "status IN ('queued','running','failed','paused','review') AND "
                            "target_profile->>'route_type'='local_fastembed' AND "
                            "target_profile->>'model_reference'=%s LIMIT 1", (model_name,))
                        if cursor.fetchone():
                            usage.append('pending embedding rebuild')
                    return usage
        except psycopg.Error as error:
            raise EmbeddingProfileError("Unable to check whether the local model is in use.") from error

    @staticmethod
    def validate_chunk_target(value):
        from shared.embedding_chunk_target import validate_chunk_target
        try:
            validate_chunk_target(value)
        except ValueError as error:
            raise EmbeddingProfileError(str(error)) from error

    @staticmethod
    def validate_batch_size(embedding_batch_size: int) -> None:
        if not 1 <= embedding_batch_size <= MAX_EMBEDDING_BATCH_SIZE:
            raise EmbeddingProfileError(
                f"Chunks per embedding request must be between 1 and {MAX_EMBEDDING_BATCH_SIZE}."
            )

    def _stage_change(self, target: dict) -> bool:
        """Keep the searchable profile intact until stored chunks have been rebuilt."""
        from app.services.embedding_rebuild_service import EmbeddingRebuildError, EmbeddingRebuildService
        from app.services.embedding_preparation import resolve_preparation

        rebuild = EmbeddingRebuildService(self.database_url, audit_context=self.audit_context)
        try:
            if self.count_indexed_documents() == 0:
                pending = rebuild.latest()
                if pending and not pending.get('activated') and pending['status'] in {'queued', 'running', 'failed', 'paused', 'review'}:
                    raise EmbeddingProfileError('Finish or cancel the pending embedding rebuild first.')
                return False
            resolved = resolve_preparation(target)
            with psycopg.connect(self.database_url) as connection:
                current = connection.execute(
                    'SELECT route_type,litellm_model_id,fastembed_model_name,vector_dimensions,chunk_chars,chunk_target_tokens '
                    'FROM ai.embedding_profiles WHERE is_default AND is_active LIMIT 1'
                ).fetchone()
                stale = connection.execute(
                    "SELECT EXISTS(SELECT 1 FROM indexing.documents WHERE status='indexed' "
                    'AND preparation_id IS DISTINCT FROM %s)',
                    (resolved['generation_preparation_id'],),
                ).fetchone()[0]
            identity = (target['route_type'],
                        target['model_reference'] if target['route_type'] == 'cloud_litellm' else None,
                        target['model_reference'] if target['route_type'] == 'local_fastembed' else None,
                        target['vector_dimensions'], target.get('chunk_chars'), target.get('chunk_target_tokens', 400))
            if current != identity or stale or getattr(self, 'replace_pending', False):
                if getattr(self, 'replace_pending', False):
                    rebuild.schedule(target, replace=True)
                else:
                    rebuild.schedule(target)
                return True
            pending = rebuild.latest()
            if pending and not pending.get('activated') and pending['status'] in {'queued', 'running', 'failed', 'paused', 'review'}:
                raise EmbeddingProfileError('Finish or cancel the pending embedding rebuild first.')
            return False
        except EmbeddingRebuildError as error:
            raise EmbeddingProfileError(str(error)) from error
        except EmbeddingProfileError:
            raise
        except (psycopg.Error, OSError, RuntimeError, ValueError) as error:
            raise EmbeddingProfileError(f'Unable to prepare the embedding rebuild: {error}') from error

    @staticmethod
    def _guard_direct_change(cursor, target: dict) -> None:
        """Fence a first file finishing between the inventory check and direct save."""
        from app.services.embedding_rebuild_service import INDEXING_GATE
        cursor.execute('SELECT pg_advisory_xact_lock(%s)', (INDEXING_GATE,))
        cursor.execute("SELECT EXISTS(SELECT 1 FROM indexing.index_documents m JOIN indexing.index_versions v ON v.id=m.index_id WHERE v.role='active')")
        if not cursor.fetchone()[0]:
            return
        cursor.execute('SELECT route_type,litellm_model_id,fastembed_model_name,vector_dimensions,chunk_chars,chunk_target_tokens '
                       'FROM ai.embedding_profiles WHERE is_default AND is_active LIMIT 1')
        current = cursor.fetchone()
        intended = (target['route_type'],
                    target['model_reference'] if target['route_type'] == 'cloud_litellm' else None,
                    target['model_reference'] if target['route_type'] == 'local_fastembed' else None,
                    target['vector_dimensions'], target.get('chunk_chars'), target.get('chunk_target_tokens', 400))
        if current != intended:
            raise EmbeddingProfileError('The corpus changed while applying this selection. Apply it again to start re-embedding.')

    def set_cloud_selection(self, model: LiteLlmModel, vector_dimensions: int,
                            embedding_batch_size: int = DEFAULT_CLOUD_EMBEDDING_BATCH_SIZE,
                            chunk_chars: int | None = None, chunk_target_tokens: int = 400) -> CloudEmbeddingSelection:
        self.validate_chunk_target(chunk_target_tokens)
        from shared.cloud_embedding_policy import cloud_preparation, fixed_embedding_dimensions
        from shared.embedding_policy import EmbeddingPolicyError
        try:
            preparation = cloud_preparation(str(model.litellm_params.get('model') or
                                                f'{model.provider}/{model.provider_model_name}'), chunk_chars, chunk_target_tokens)
        except EmbeddingPolicyError as error:
            raise EmbeddingProfileError(str(error)) from error
        if vector_dimensions <= 0:
            raise EmbeddingProfileError("Vector dimensions must be greater than zero.")
        fixed_dimensions = fixed_embedding_dimensions(preparation.policy.model)
        if fixed_dimensions and vector_dimensions != fixed_dimensions:
            raise EmbeddingProfileError(f'{preparation.policy.model} requires {fixed_dimensions} vector dimensions.')
        self.validate_batch_size(embedding_batch_size)
        chunk_chars = preparation.policy.max_tokens if preparation.policy.tokenizer == 'unicode-characters' else None

        if self._stage_change({'route_type': 'cloud_litellm', 'model_reference': model.model_id,
                               'vector_dimensions': vector_dimensions,
                               'embedding_batch_size': embedding_batch_size, 'chunk_chars': chunk_chars, 'chunk_target_tokens': chunk_target_tokens}):
            return CloudEmbeddingSelection(model.model_id, model.model_name, vector_dimensions,
                                           embedding_batch_size, chunk_chars, chunk_target_tokens)

        profile_query = """
            INSERT INTO ai.embedding_profiles (
                profile_name,
                route_type,
                litellm_model_id,
                vector_dimensions,
                embedding_batch_size,
                chunk_chars,
                chunk_target_tokens,
                is_default,
                is_active
            )
            VALUES (%s, 'cloud_litellm', %s, %s, %s, %s, %s, true, true)
            ON CONFLICT (profile_name) DO UPDATE SET
                route_type = 'cloud_litellm',
                litellm_model_id = EXCLUDED.litellm_model_id,
                fastembed_model_name = NULL,
                vector_dimensions = EXCLUDED.vector_dimensions,
                embedding_batch_size = EXCLUDED.embedding_batch_size,
                chunk_chars = EXCLUDED.chunk_chars,
                chunk_target_tokens = EXCLUDED.chunk_target_tokens,
                is_default = true,
                is_active = true,
                updated_at = now()
        """

        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    self._guard_direct_change(cursor, {'route_type': 'cloud_litellm',
                        'model_reference': model.model_id, 'vector_dimensions': vector_dimensions, 'chunk_chars': chunk_chars, 'chunk_target_tokens': chunk_target_tokens})
                    cursor.execute(
                        "UPDATE ai.embedding_profiles SET is_default = false, updated_at = now() "
                        "WHERE is_default AND profile_name <> %s",
                        (DEFAULT_CLOUD_PROFILE,),
                    )
                    cursor.execute(
                        profile_query,
                        (DEFAULT_CLOUD_PROFILE, model.model_id, vector_dimensions, embedding_batch_size, chunk_chars, chunk_target_tokens),
                    )
        except psycopg.Error as error:
            raise EmbeddingProfileError("Unable to save the cloud embedding selection.") from error

        return CloudEmbeddingSelection(
            model_id=model.model_id,
            model_name=model.model_name,
            vector_dimensions=vector_dimensions,
            embedding_batch_size=embedding_batch_size,
            chunk_chars=chunk_chars, chunk_target_tokens=chunk_target_tokens,
        )

    def set_local_selection(self, model_name: str, vector_dimensions: int,
                            embedding_batch_size: int = DEFAULT_LOCAL_EMBEDDING_BATCH_SIZE,
                            chunk_target_tokens: int = 400) -> LocalEmbeddingSelection:
        self.validate_chunk_target(chunk_target_tokens)
        from console.services.fastembed_model_service import FastEmbedModelService, FastEmbedModelError
        try:
            FastEmbedModelService.from_environment().resolve_preparation(model_name)
        except FastEmbedModelError as error:
            raise EmbeddingProfileError(str(error)) from error
        if vector_dimensions <= 0:
            raise EmbeddingProfileError("Vector dimensions must be greater than zero.")
        self.validate_batch_size(embedding_batch_size)
        if self._stage_change({'route_type': 'local_fastembed', 'model_reference': model_name,
                               'vector_dimensions': vector_dimensions,
                               'embedding_batch_size': embedding_batch_size, 'chunk_target_tokens': chunk_target_tokens}):
            return LocalEmbeddingSelection(model_name, vector_dimensions, embedding_batch_size, chunk_target_tokens)
        query = """
            INSERT INTO ai.embedding_profiles (
                profile_name, route_type, fastembed_model_name,
                vector_dimensions, embedding_batch_size, chunk_target_tokens, is_default, is_active
            )
            VALUES (%s, 'local_fastembed', %s, %s, %s, %s, true, true)
            ON CONFLICT (profile_name) DO UPDATE SET
                route_type = 'local_fastembed',
                litellm_model_id = NULL,
                chunk_chars = NULL,
                chunk_target_tokens = EXCLUDED.chunk_target_tokens,
                fastembed_model_name = EXCLUDED.fastembed_model_name,
                vector_dimensions = EXCLUDED.vector_dimensions,
                embedding_batch_size = EXCLUDED.embedding_batch_size,
                is_default = true,
                is_active = true,
                updated_at = now()
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    self._guard_direct_change(cursor, {'route_type': 'local_fastembed',
                        'model_reference': model_name, 'vector_dimensions': vector_dimensions, 'chunk_target_tokens': chunk_target_tokens})
                    cursor.execute(
                        "UPDATE ai.embedding_profiles SET is_default = false, updated_at = now() "
                        "WHERE is_default AND profile_name <> %s",
                        (DEFAULT_LOCAL_PROFILE,),
                    )
                    cursor.execute(query, (DEFAULT_LOCAL_PROFILE, model_name, vector_dimensions,
                                           embedding_batch_size, chunk_target_tokens))
        except psycopg.Error as error:
            raise EmbeddingProfileError("Unable to save the local embedding selection.") from error
        return LocalEmbeddingSelection(model_name=model_name, vector_dimensions=vector_dimensions,
                                       embedding_batch_size=embedding_batch_size, chunk_target_tokens=chunk_target_tokens)

    def set_active_route(self, route_type: str) -> str:
        # Legacy route-selection endpoint must validate just like Apply.
        if route_type == 'local_fastembed':
            from console.services.fastembed_model_service import FastEmbedModelService, FastEmbedModelError
            selection = self.get_local_selection()
            if selection:
                try:
                    FastEmbedModelService.from_environment().resolve_preparation(selection.model_name)
                except FastEmbedModelError as error:
                    raise EmbeddingProfileError(str(error)) from error
        elif route_type == 'cloud_litellm':
            from console.services.litellm_model_service import LiteLlmModelService, LiteLlmModelError
            from shared.cloud_embedding_policy import cloud_preparation
            from shared.embedding_policy import EmbeddingPolicyError
            selection = self.get_cloud_selection()
            if selection:
                try:
                    model = LiteLlmModelService.from_environment().get_model(selection.model_id)
                    cloud_preparation(str(model.litellm_params.get('model') or f'{model.provider}/{model.provider_model_name}'), selection.chunk_chars, selection.chunk_target_tokens)
                except (EmbeddingPolicyError, LiteLlmModelError) as error:
                    raise EmbeddingProfileError(str(error)) from error
        profile_name = {
            "cloud_litellm": DEFAULT_CLOUD_PROFILE,
            "local_fastembed": DEFAULT_LOCAL_PROFILE,
        }.get(route_type)
        if profile_name is None:
            raise EmbeddingProfileError("Select either cloud Bifrost or local FastEmbed.")
        selection = self.get_local_selection() if route_type == 'local_fastembed' else self.get_cloud_selection()
        if selection is not None:
            reference = selection.model_name if route_type == 'local_fastembed' else selection.model_id
            if self._stage_change({'route_type': route_type, 'model_reference': reference,
                                   'vector_dimensions': selection.vector_dimensions,
                                   'embedding_batch_size': selection.embedding_batch_size,
                                   'chunk_chars': getattr(selection, 'chunk_chars', None), 'chunk_target_tokens': selection.chunk_target_tokens}):
                return route_type
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    if selection is not None:
                        self._guard_direct_change(cursor, {'route_type': route_type,
                            'model_reference': reference, 'vector_dimensions': selection.vector_dimensions,
                            'chunk_chars': getattr(selection, 'chunk_chars', None), 'chunk_target_tokens': selection.chunk_target_tokens})
                    cursor.execute(
                        "SELECT 1 FROM ai.embedding_profiles WHERE profile_name = %s AND is_active",
                        (profile_name,),
                    )
                    if cursor.fetchone() is None:
                        raise EmbeddingProfileError("Configure a model for this embedding route first.")
                    # Clear the current default before promoting the target. The
                    # partial unique index is checked row-by-row, so combining
                    # these changes in one UPDATE can briefly create two defaults.
                    cursor.execute(
                        "UPDATE ai.embedding_profiles SET is_default = false, updated_at = now() "
                        "WHERE is_default",
                    )
                    cursor.execute(
                        "UPDATE ai.embedding_profiles SET is_default = true, updated_at = now() "
                        "WHERE profile_name = %s",
                        (profile_name,),
                    )
        except EmbeddingProfileError:
            raise
        except psycopg.Error as error:
            raise EmbeddingProfileError("Unable to change the active embedding route.") from error
        return route_type

    def clear_cloud_selection(self, model_id: str) -> None:
        """Remove only the selection the administrator saw, without choosing a fallback."""
        from app.services.embedding_rebuild_service import EmbeddingRebuildService
        pending = EmbeddingRebuildService(self.database_url).latest()
        if pending and not pending.get('activated') and pending['status'] in {'queued', 'running', 'failed', 'paused', 'review'}:
            raise EmbeddingProfileError('Finish or cancel the pending embedding rebuild first.')
        if self.get_active_route() == 'cloud_litellm' and self.count_indexed_documents():
            raise EmbeddingProfileError('Choose another embedding model and complete re-embedding before clearing the active model.')
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM ai.embedding_profiles WHERE profile_name=%s "
                        "AND route_type='cloud_litellm' AND litellm_model_id=%s RETURNING id",
                        (DEFAULT_CLOUD_PROFILE, model_id),
                    )
                    if cursor.fetchone() is None:
                        raise EmbeddingProfileError('The cloud selection changed or was already cleared. Reload the page.')
        except psycopg.Error as error:
            raise EmbeddingProfileError('Unable to clear the cloud embedding selection.') from error
