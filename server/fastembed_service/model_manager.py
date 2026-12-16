"""Manage the local embedding catalogue, verified cache and inference sessions.

ModelManager downloads model files and publisher metadata, writes readiness
markers and runs local inference. The wizard can observe each verification step.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import gc
import json
import logging
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock

from fastembed import TextEmbedding

from shared.fastembed_cache import model_cache_directory, model_ready_marker
from fastembed_service.accelerator import use_cuda
from shared.embedding_policy import EmbeddingPolicyError, EmbeddingInputTooLong


logger = logging.getLogger(__name__)


class ModelManagerError(RuntimeError):
    """Raised when a local model operation fails."""


class ModelInferenceError(ModelManagerError):
    """Raised when model inference still fails after reloading its runtime."""


class ModelInputTooLong(ModelManagerError):
    pass


@dataclass(frozen=True, slots=True)
class ModelRecord:
    model_name: str
    description: str
    license: str
    size_gb: float
    dimensions: int
    downloaded: bool


class ModelManager:
    """Resolve catalog names into cached models under one service cache root."""

    def __init__(self, cache_root: str) -> None:
        self.cache_root = Path(cache_root).resolve()
        self.cuda = use_cuda()
        self._model_lock = Lock()

    def list_models(self) -> list[ModelRecord]:
        models = [self._from_catalog(item) for item in TextEmbedding.list_supported_models()]
        return sorted(models, key=lambda model: model.model_name.casefold())

    def get_model(self, model_name: str) -> ModelRecord:
        model = next((item for item in self.list_models() if item.model_name == model_name), None)
        if model is None:
            raise ModelManagerError("The selected model is not supported by this FastEmbed version.")
        return model

    def download_model(self, model_name: str, *, progress=None) -> ModelRecord:
        """Download a catalog model and publish readiness after a dimension-checked probe.

        The optional callback receives a step name before each operation.
        Only the supervisor can report completion after publishing the cache.
        """
        model = self.get_model(model_name)
        cache_dir = model_cache_directory(self.cache_root, model_name)
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            embedding_model = TextEmbedding(model_name=model_name, cache_dir=str(cache_dir), cuda=self.cuda)
            from fastembed_service.preparation import resolve
            if progress:
                progress('metadata')
            resolve(model_name, embedding_model.model, cache_dir, fetch_metadata=True)
            self.preparation.cache_clear()
            if progress:
                progress('embedding')
            vector = next(iter(embedding_model.embed(["RokoRAG local model readiness check."])))
            if progress:
                progress('dimensions')
            if len(vector) != model.dimensions:
                raise ModelManagerError(
                    f"FastEmbed returned {len(vector)} dimensions; the catalog reports {model.dimensions}."
                )
            if progress:
                progress('saving')
            marker = model_ready_marker(self.cache_root, model_name)
            temporary_marker = marker.with_suffix(".tmp")
            temporary_marker.write_text(
                json.dumps({"model_name": model_name, "dimensions": model.dimensions}),
                encoding="utf-8",
            )
            temporary_marker.replace(marker)
            self._load_model.cache_clear()
        except ModelManagerError:
            raise
        except Exception as error:
            logger.exception("Unable to download and initialize FastEmbed model %s.", model_name)
            raise ModelManagerError(
                f"Unable to download and initialize {model_name}: {self._exception_detail(error)}"
            ) from error
        return self.get_model(model_name)

    def delete_model(self, model_name: str) -> None:
        self.get_model(model_name)
        cache_dir = model_cache_directory(self.cache_root, model_name)
        self._load_model.cache_clear()
        self.preparation.cache_clear()
        if cache_dir.exists():
            try:
                shutil.rmtree(cache_dir)
            except OSError as error:
                raise ModelManagerError(f"Unable to remove downloaded model {model_name}.") from error

    def embed(self, model_name: str, texts: list[str], dimensions: int, *, query: bool = False) -> list[list[float]]:
        model = self.get_model(model_name)
        if not model.downloaded:
            raise ModelManagerError(f"FastEmbed model {model_name} has not been downloaded.")
        if model.dimensions != dimensions:
            raise ModelManagerError(
                f"FastEmbed model {model_name} has {model.dimensions} dimensions; the job expects {dimensions}."
            )
        # Validation happens outside recovery: bad inputs must not poison the
        # inference runtime or cause a GPU reload.
        prepared = self.preparation(model_name)
        try:
            inputs = prepared.inputs(texts, query=query)
        except EmbeddingInputTooLong as error:
            raise ModelInputTooLong(str(error)) from error
        except EmbeddingPolicyError as error:
            raise ModelManagerError(str(error)) from error
        first_error = None
        for attempt in range(2):
            loaded = None
            try:
                # Cache misses and recovery must not load duplicate model copies
                # concurrently. Inference happens outside the lock so configured
                # request concurrency is still available during normal operation.
                with self._model_lock:
                    loaded = self._load_model(model_name)
                # The verified adapter owns prompts; raw embed avoids a backend
                # adding a second instruction through query_embed/passage_embed.
                source = loaded.embed(inputs)
                vectors = [[float(value) for value in vector] for vector in source]
                break
            except Exception as error:
                if attempt:
                    detail = self._exception_detail(error)
                    if first_error is not None:
                        detail = f"{detail}; initial failure: {self._exception_detail(first_error)}"
                    raise ModelInferenceError(
                        f"FastEmbed inference failed for {model_name} after reloading the model runtime: {detail}"
                    ) from error
                first_error = error
                logger.warning(
                    "FastEmbed inference failed for %s; reloading the model runtime before one retry.",
                    model_name,
                    exc_info=True,
                )
                # ONNX Runtime can leave a cached CUDA session unusable after an
                # execution failure. Drop it and retry once with a new session.
                if loaded is not None:
                    del loaded
                with self._model_lock:
                    self._load_model.cache_clear()
                    gc.collect()
        if len(vectors) != len(texts) or any(len(vector) != dimensions for vector in vectors):
            raise ModelManagerError(f"FastEmbed model {model_name} returned an invalid embedding batch.")
        return vectors

    @staticmethod
    def _exception_detail(error: Exception) -> str:
        message = str(error).strip()
        return f"{type(error).__name__}: {message}" if message else type(error).__name__

    @lru_cache(maxsize=4)
    def preparation(self, model_name: str):
        from fastembed_service.preparation import resolve
        cache_dir = model_cache_directory(self.cache_root, model_name)
        try:
            backend = TextEmbedding(model_name=model_name, cache_dir=str(cache_dir),
                                    lazy_load=True, local_files_only=True).model
            return resolve(model_name, backend, cache_dir)
        except (EmbeddingPolicyError, OSError, ValueError) as error:
            raise ModelManagerError(str(error)) from error

    def resolve_policy(self, model_name: str):
        from fastembed_service.preparation import resolve
        cache_dir = model_cache_directory(self.cache_root, model_name)
        try:
            backend = TextEmbedding(model_name=model_name, cache_dir=str(cache_dir),
                                    lazy_load=True, local_files_only=True).model
            result = resolve(model_name, backend, cache_dir, fetch_metadata=True)
            self.preparation.cache_clear()
            return result.policy.public()
        except (EmbeddingPolicyError, OSError, ValueError) as error:
            raise ModelManagerError(str(error)) from error

    @lru_cache(maxsize=4)
    def _load_model(self, model_name: str) -> TextEmbedding:
        return TextEmbedding(
            model_name=model_name,
            cuda=self.cuda,
            local_files_only=True,
            cache_dir=str(model_cache_directory(self.cache_root, model_name)),
        )

    def _from_catalog(self, item: dict) -> ModelRecord:
        model_name = str(item["model"])
        return ModelRecord(
            model_name=model_name,
            description=str(item.get("description") or "Dense text embedding model."),
            license=str(item.get("license") or "unspecified"),
            size_gb=float(item.get("size_in_GB") or 0),
            dimensions=int(item["dim"]),
            downloaded=model_ready_marker(self.cache_root, model_name).is_file(),
        )
