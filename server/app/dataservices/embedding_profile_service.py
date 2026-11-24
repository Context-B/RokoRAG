# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import psycopg

from app.core.config import settings
from app.models.entities import EmbeddingProfile


class EmbeddingProfileService:
    def get_active_profile(self) -> EmbeddingProfile:
        query = """
            SELECT
                profile.id,
                profile.profile_name,
                profile.route_type,
                profile.vector_dimensions,
                profile.embedding_batch_size,
                profile.bifrost_model_id,
                profile.fastembed_model_name,
                profile.is_default,
                profile.is_active,
                profile.created_at,
                profile.updated_at,
                profile.chunk_chars,
                profile.chunk_target_tokens
            FROM ai.embedding_profiles AS profile
            WHERE profile.is_default
              AND profile.is_active
            LIMIT 1
        """
        with psycopg.connect(settings.database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query)
                row = cursor.fetchone()

        if row is None:
            raise RuntimeError("No active default embedding profile is configured.")

        return EmbeddingProfile(
            id=row[0],
            profile_name=row[1],
            route_type=row[2],
            vector_dimensions=row[3],
            embedding_batch_size=row[4],
            bifrost_model_id=row[5],
            fastembed_model_name=row[6],
            is_default=row[7],
            is_active=row[8],
            created_at=row[9],
            updated_at=row[10],
            chunk_chars=row[11],
            chunk_target_tokens=row[12],
        )
