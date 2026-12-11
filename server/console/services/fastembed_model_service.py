# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from http.client import RemoteDisconnected
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


class FastEmbedModelError(RuntimeError):
    """Raised when the FastEmbed service cannot complete a model operation."""


@dataclass(frozen=True, slots=True)
class FastEmbedModel:
    model_name: str
    description: str
    license: str
    size_gb: float
    dimensions: int
    downloaded: bool


class FastEmbedModelService:
    def __init__(self, base_url: str, timeout_seconds: float = 3600) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_environment(cls) -> FastEmbedModelService:
        return cls(os.environ.get("FASTEMBED_URL", "http://fastembed:8020"))

    def list_models(self) -> list[FastEmbedModel]:
        return [self._model(item) for item in self._request("GET", "/models")]

    def get_model(self, model_name: str) -> FastEmbedModel:
        payload = self._request("GET", f"/models/{quote(model_name, safe='')}")
        return self._model(payload)

    def download_model(self, model_name: str) -> FastEmbedModel:
        payload = self._request(
            "POST",
            "/models/download",
            {"model_name": model_name},
        )
        return self._model(payload)

    def delete_model(self, model_name: str) -> None:
        self._request("DELETE", f"/models/{quote(model_name, safe='')}")

    def download_status(self, name: str) -> dict:
        """Read the wizard transfer snapshot, including optional received and total bytes."""
        return self._request('GET', '/downloads/' + quote(name, safe=''), timeout_seconds=5)

    def start_download(self, name: str) -> dict:
        """Start or join an isolated wizard transfer and return its initial snapshot."""
        return self._request('POST', '/downloads/start', {'model_name': name}, timeout_seconds=5)

    def stop_download(self, name: str) -> dict:
        """Request cancellation and return without waiting for partial files to be removed."""
        return self._request('POST', '/downloads/stop', {'model_name': name}, timeout_seconds=5)

    def resolve_preparation(self, model_name: str) -> dict:
        return self._request('POST', '/preparation/resolve', {'model_name': model_name})

    def input_token_limit(self, model_name: str) -> int | None:
        policy = self._request('GET', '/preparation/' + quote(model_name, safe=''), timeout_seconds=3)
        limit = policy.get('max_tokens') if isinstance(policy, dict) else None
        return limit if type(limit) is int and limit > 0 else None

    def runtime_device(self) -> str | None:
        payload = self._request('GET', '/health', timeout_seconds=3)
        device = payload.get('device') if isinstance(payload, dict) else None
        return device if device in {'cpu', 'cuda'} else None

    def _request(self, method: str, path: str, body: dict | None = None, *, timeout_seconds: float | None = None):
        request = Request(
            f"{self.base_url}{path}",
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            method=method,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds if timeout_seconds is None else timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            try:
                detail = json.loads(error.read().decode("utf-8")).get("detail")
            except (json.JSONDecodeError, AttributeError):
                detail = None
            raise FastEmbedModelError(detail or "The FastEmbed service rejected the request.") from error
        except (URLError, RemoteDisconnected, TimeoutError, json.JSONDecodeError) as error:
            raise FastEmbedModelError(f"Unable to reach the FastEmbed service at {self.base_url}.") from error

    @staticmethod
    def _model(item: dict) -> FastEmbedModel:
        try:
            return FastEmbedModel(
                model_name=str(item["model_name"]),
                description=str(item["description"]),
                license=str(item["license"]),
                size_gb=float(item["size_gb"]),
                dimensions=int(item["dimensions"]),
                downloaded=bool(item["downloaded"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise FastEmbedModelError("The FastEmbed service returned an invalid model record.") from error
