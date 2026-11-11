# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
from http.client import RemoteDisconnected
from dataclasses import dataclass
from functools import lru_cache
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.core.config import settings


class LiteLlmModelResolutionError(RuntimeError):
    """Raised when a referenced Bifrost deployment cannot be resolved."""


class LiteLlmCredentialError(LiteLlmModelResolutionError):
    """Credential acquisition already failed; pause the run instead of retrying files."""


@dataclass(frozen=True, slots=True)
class LiteLlmModelReference:
    model_id: str
    model_name: str
    mode: str
    output_vector_size: int | None
    is_active: bool


class LiteLlmModelService:
    @lru_cache(maxsize=32)
    def get_model(self, model_id: str) -> LiteLlmModelReference:
        query = urlencode({"litellm_model_id": model_id})
        payload = self._request("GET", f"/v2/model/info?{query}")

        for item in payload.get("data", []):
            info = item.get("model_info") or {}
            if str(info.get("id") or "") != model_id:
                continue
            return LiteLlmModelReference(
                model_id=model_id,
                model_name=str((item.get("litellm_params") or {}).get("model") or model_id),
                mode=str(info.get("mode") or ""),
                output_vector_size=info.get("output_vector_size"),
                is_active=not bool(info.get("blocked")),
            )

        raise LiteLlmModelResolutionError(
            f"The configured Bifrost model deployment {model_id} no longer exists."
        )

    def embed(self, model: LiteLlmModelReference, text: str, *, sync_run: dict | None = None) -> list[float]:
        return self.embed_batch(model, [text], sync_run=sync_run)[0]

    def embed_batch(
        self,
        model: LiteLlmModelReference,
        texts: list[str],
        *,
        sync_run: dict | None = None,
        input_type: str = 'document',
    ) -> list[list[float]]:
        # Model names are routing groups and can contain stale or unrelated IDs.
        # The profile selects one registered deployment, so route by its exact ID.
        body = {"model": model.model_id, "input": texts}
        if sync_run:
            body['metadata'] = {'rokorag_sync_run': sync_run}
        if input_type not in {'query', 'document'}:
            raise ValueError('Unknown embedding input type')
        if input_type == 'query':
            body.setdefault('metadata', {})['rokorag_embedding_input_type'] = input_type
        payload = self._request(
            "POST",
            "/embeddings",
            body,
        )
        data = payload.get("data") or []
        if len(data) != len(texts):
            raise LiteLlmModelResolutionError(
                f"Bifrost returned an invalid embedding batch for model {model.model_name}."
            )
        try:
            indexed = [(int(item.get("index", position)), item)
                       for position, item in enumerate(data)]
            ordered = [item for _, item in sorted(indexed, key=lambda pair: pair[0])]
            if sorted(index for index, _ in indexed) != list(range(len(texts))):
                raise ValueError("Embedding indexes do not match the request.")
            return [[float(value) for value in item["embedding"]] for item in ordered]
        except (KeyError, TypeError, ValueError) as error:
            raise LiteLlmModelResolutionError(
                f"Bifrost returned an invalid embedding batch for model {model.model_name}."
            ) from error

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        request = Request(
            f"{settings.litellm_url.rstrip('/')}{path}",
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            method=method,
            headers={
                "Authorization": f"Bearer {settings.litellm_master_key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=60) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            if ((error.headers or {}).get('X-ROKORAG-Failure') == 'credential_unavailable'
                    or (error.code == 503 and 'ROKORAG_CREDENTIAL_UNAVAILABLE:' in detail)):
                raise LiteLlmCredentialError(f'Native credential lookup failed: {detail}') from error
            raise LiteLlmModelResolutionError(f"Bifrost rejected the request: {detail}") from error
        except (URLError, RemoteDisconnected, TimeoutError, json.JSONDecodeError) as error:
            raise LiteLlmModelResolutionError(
                "Unable to communicate with Bifrost."
            ) from error
