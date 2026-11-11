# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from app.dataservices.embedding_profile_service import EmbeddingProfileService
from app.dataservices.litellm_model_service import LiteLlmModelService
from app.models.entities import EmbeddingProfile


class EmbeddingService:
    def __init__(
        self,
        profile_service: EmbeddingProfileService | None = None,
        litellm_model_service: LiteLlmModelService | None = None,
    ) -> None:
        self.profile_service = profile_service or EmbeddingProfileService()
        self.litellm_model_service = litellm_model_service or LiteLlmModelService()

    def get_active_profile(self) -> EmbeddingProfile:
        return self.profile_service.get_active_profile()

    def embed(self, text: str) -> list[float]:
        profile = self.get_active_profile()
        print(f"Embedding chunk using {profile.route_type} profile {profile.profile_name}.")

        if profile.route_type == "cloud_litellm":
            return self._embed_with_litellm(text, profile)

        raise ValueError(f"Unsupported embedding route: {profile.route_type}")

    def _embed_with_litellm(self, text: str, profile: EmbeddingProfile) -> list[float]:
        if not profile.litellm_model_id:
            raise RuntimeError("The cloud embedding profile has no Bifrost model assigned.")
        model = self.litellm_model_service.get_model(profile.litellm_model_id)
        if not model.is_active or model.mode != "embedding":
            raise RuntimeError(f"Bifrost model {model.model_name} is not an active embedding model.")
        from shared.cloud_embedding_policy import cloud_preparation
        text = cloud_preparation(model.model_name, profile.chunk_chars, profile.chunk_target_tokens).inputs([text])[0]
        embedding = self.litellm_model_service.embed(model, text)
        if len(embedding) != profile.vector_dimensions:
            raise RuntimeError(
                f"Bifrost model {model.model_name} returned {len(embedding)} dimensions; "
                f"the active profile expects {profile.vector_dimensions}."
            )
        return embedding

    def embed_cloud(
        self,
        text: str,
        litellm_model_id: str,
        vector_dimensions: int,
        sync_run: dict | None = None,
        *, input_type: str = 'document', chunk_chars: int | None = None, chunk_target_tokens: int = 400,
    ) -> list[float]:
        return self.embed_cloud_batch([text], litellm_model_id, vector_dimensions, sync_run=sync_run,
                                     input_type=input_type, chunk_chars=chunk_chars, chunk_target_tokens=chunk_target_tokens)[0]

    def embed_cloud_batch(
        self,
        texts: list[str],
        litellm_model_id: str,
        vector_dimensions: int,
        sync_run: dict | None = None,
        *, input_type: str = 'document', chunk_chars: int | None = None, chunk_target_tokens: int = 400,
    ) -> list[list[float]]:
        model = self.litellm_model_service.get_model(litellm_model_id)
        if not model.is_active or model.mode != "embedding":
            raise RuntimeError(f"Bifrost model {model.model_name} is not an active embedding model.")
        from shared.cloud_embedding_policy import cloud_preparation
        if input_type not in {'query', 'document'}:
            raise ValueError('Unknown embedding input type')
        texts = cloud_preparation(model.model_name, chunk_chars, chunk_target_tokens).inputs(texts, query=input_type == 'query')
        options = {'sync_run': sync_run} if sync_run else {}
        if input_type == 'query':
            options['input_type'] = input_type
        embeddings = self.litellm_model_service.embed_batch(model, texts, **options)
        if len(embeddings) != len(texts) or any(len(embedding) != vector_dimensions for embedding in embeddings):
            raise RuntimeError(
                f"Bifrost model {model.model_name} returned an invalid embedding batch; "
                f"the indexing request expects {len(texts)} vectors with {vector_dimensions} dimensions."
            )
        return embeddings
