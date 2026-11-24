"""Manage model deployments from the console through BifrostModelService.

Model mutations use PostgreSQL. Synchronization and model metadata requests
call the configured gateway over HTTP.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
from http.client import RemoteDisconnected
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4
from shared.bifrost_settings import environment_value
from shared.model_sources import ModelSourceStore, ModelSourceError


class BifrostModelError(RuntimeError):
    """Raised when Bifrost model management fails."""


@dataclass(slots=True)
class BifrostModel:
    model_id: str
    model_name: str
    provider: str
    provider_model_name: str
    api_base: str = ""
    api_version: str = ""
    is_active: bool = True
    mode: str = ""
    output_vector_size: int | None = None
    bifrost_params: dict[str, Any] = field(default_factory=dict)
    model_info: dict[str, Any] = field(default_factory=dict)
    source_id: str = ""
    source_name: str = ""
    sync_state: str = "pending"
    obsolete: bool = False

    @property
    def purpose_label(self) -> str:
        labels = {
            "chat": "Chat / text generation",
            "completion": "Text completion",
            "embedding": "Embeddings",
            "image_generation": "Image generation",
            "audio_speech": "Text to speech",
            "audio_transcription": "Audio transcription",
            "rerank": "Reranking",
        }
        return labels.get(self.mode, self.mode.replace("_", " ").title() if self.mode else "Unknown purpose")

    @property
    def applicability_summary(self) -> str:
        if self.mode == "embedding" and self.output_vector_size:
            return f"Creates {self.output_vector_size}-dimensional vectors for semantic search."
        summaries = {
            "embedding": "Creates vectors for semantic search and similarity matching.",
            "chat": "Generates conversational or structured text responses.",
            "completion": "Generates text continuations.",
            "image_generation": "Generates images from prompts.",
            "audio_speech": "Generates speech audio from text.",
            "audio_transcription": "Transcribes audio into text.",
            "rerank": "Reorders search results by relevance.",
        }
        return summaries.get(self.mode, "Bifrost did not report a primary purpose for this deployment.")

    @property
    def capability_labels(self) -> list[str]:
        capabilities = (
            ("supports_vision", "Vision input"),
            ("supports_pdf_input", "PDF input"),
            ("supports_embedding_image_input", "Image embeddings"),
            ("supports_function_calling", "Function calling"),
            ("supports_tool_choice", "Tool choice"),
            ("supports_reasoning", "Reasoning"),
            ("supports_web_search", "Web search"),
            ("supports_audio_input", "Audio input"),
            ("supports_audio_output", "Audio output"),
        )
        return [label for field_name, label in capabilities if self.model_info.get(field_name) is True]

    @classmethod
    def from_api(cls, value: dict[str, Any]) -> BifrostModel:
        """Convert gateway metadata into a model view, including legacy responses."""
        params = value.get("bifrost_params", value.get("litellm_params")) or {}
        info = value.get("model_info") or {}
        provider_model = str(params.get("model") or "")
        provider, separator, provider_model_name = provider_model.partition("/")
        if not separator:
            provider_model_name = provider_model
            provider = str(params.get("custom_llm_provider") or "")

        return cls(
            model_id=str(info.get("id") or value.get("model_id") or ""),
            model_name=provider_model_name or str(info.get("id") or value.get("model_id") or ""),
            provider=provider,
            provider_model_name=provider_model_name,
            api_base=str(params.get("api_base") or ""),
            api_version=str(params.get("api_version") or ""),
            is_active=not bool(info.get("blocked") or value.get("blocked")),
            mode=str(info.get("mode") or ""),
            output_vector_size=info.get("output_vector_size"),
            bifrost_params=params,
            model_info=info,
        )


@dataclass(slots=True)
class BifrostModelInput:
    model_name: str
    source_id: str
    provider_model_name: str
    is_active: bool = True

    def validate(self) -> dict[str, str]:
        errors = {}
        for field_name in ("model_name", "source_id", "provider_model_name"):
            if not getattr(self, field_name).strip():
                errors[field_name] = "This field is required."
        return errors


class BifrostModelService:
    def __init__(self, base_url: str, master_key: str, timeout_seconds: float = 15) -> None:
        self.base_url = base_url.rstrip("/")
        self.master_key = master_key
        self.timeout_seconds = timeout_seconds
        self.store = ModelSourceStore()

    @classmethod
    def from_environment(cls) -> BifrostModelService:
        """Build a console gateway client using canonical or legacy settings."""
        return cls(
            base_url=environment_value("BIFROST_URL", "http://bifrost:4000"),
            master_key=environment_value("BIFROST_MASTER_KEY", "change-me"),
        )

    def _view(self, row, metadata=None):
        source = self.store.source(row['source_id'])
        model = BifrostModel.from_api(metadata or {})
        model.model_id = str(row['id'])
        model.model_name = row['provider_model_name']
        model.provider = source.provider
        model.provider_model_name = row['provider_model_name']
        model.source_id = str(row['source_id'])
        model.source_name = source.label
        model.api_base = source.endpoint
        model.api_version = source.api_version
        model.is_active = row['is_active']
        model.sync_state = row['sync_state']
        return model

    def list_models(self) -> list[BifrostModel]:
        try:
            metadata = {str(v.get('model_info', {}).get('id')): v
                        for v in self._request('GET', '/v2/model/info').get('data', [])}
        except BifrostModelError as error:
            raise BifrostModelError(
                'Unable to inventory Bifrost deployments. The model list cannot be verified; '
                f'restore Bifrost connectivity and reload. {error}'
            ) from error
        try:
            models = [self._view(row, metadata.get(str(row['id']))) for row in self.store.deployments()]
            registered = {model.model_id for model in models}
            for identifier, value in metadata.items():
                if identifier not in registered:
                    model = BifrostModel.from_api(value)
                    model.obsolete = True
                    model.is_active = False  # Never offer obsolete records for new assignments.
                    model.sync_state = 'obsolete'
                    model.source_name = 'No registered provider connection'
                    models.append(model)
            return models
        except ModelSourceError as error:
            raise BifrostModelError(str(error)) from None

    def get_model(self, model_id: str) -> BifrostModel:
        for model in self.list_models():
            if model.model_id == model_id:
                return model
        raise BifrostModelError('Model deployment does not exist.')

    def create_model(self, model: BifrostModelInput) -> BifrostModel:
        return self.update_model(str(uuid4()), model)

    def update_model(self, model_id: str, model: BifrostModelInput) -> BifrostModel:
        try:
            self.store.save_deployment(model_id, model)
            self.synchronize(model_id)
            return self.get_model(model_id)
        except (ModelSourceError, ValueError) as error:
            raise BifrostModelError(str(error)) from None

    def synchronize(self, model_id):
        row = self.store.deployment(model_id)
        try:
            self._request('POST', f'/models/{model_id}/sync', {})
            self.store.mark(model_id, 'applied', row['revision'])
        except BifrostModelError as error:
            self.store.mark(model_id, 'failed', row['revision'])
            raise BifrostModelError(
                f'Configuration saved; Bifrost application failed: {error} Retry from the model list.'
            ) from error

    def delete_model(self, model_id: str) -> None:
        try:
            if self.store.query('SELECT 1 FROM ai.embedding_profiles WHERE bifrost_model_id=%s', (model_id,)):
                raise BifrostModelError('Select a different embedding model before deleting this deployment.')
            self.store.query('DELETE FROM ai.model_deployments WHERE id=%s', (model_id,), fetch=False)
        except ModelSourceError as error:
            raise BifrostModelError(str(error)) from None

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(
            f"{self.base_url}{path}",
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {self.master_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                response_body = response.read().decode("utf-8")
        except HTTPError as error:
            detail = self._http_error_detail(error)
            message = f"Bifrost rejected the request (HTTP {error.code})"
            raise BifrostModelError(f"{message}: {detail}" if detail else f"{message}.") from error
        except (URLError, RemoteDisconnected, TimeoutError) as error:
            raise BifrostModelError(f"Unable to reach Bifrost at {self.base_url}.") from error

        if not response_body:
            return {}
        try:
            decoded = json.loads(response_body)
        except json.JSONDecodeError as error:
            raise BifrostModelError("Bifrost returned an invalid JSON response.") from error
        return decoded if isinstance(decoded, dict) else {"data": decoded}

    def _http_error_detail(self, error: HTTPError) -> str:
        raw = error.read(65537)
        if not raw or len(raw) > 65536:
            return ""
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return ""
        detail = payload.get("detail") if isinstance(payload, dict) else None
        if not isinstance(detail, str) and isinstance(payload, dict):
            value = payload.get("error")
            detail = value.get("message") if isinstance(value, dict) else value
        if not isinstance(detail, str) and isinstance(payload, dict):
            detail = payload.get("message")
        if not isinstance(detail, str):
            return ""
        detail = " ".join(detail.split())[:1000]
        if self.master_key:
            detail = detail.replace(self.master_key, "[redacted]")
        return detail
