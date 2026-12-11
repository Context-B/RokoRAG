# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations
from threading import BoundedSemaphore

import time
import os

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Literal

from fastembed_service.config import settings
from fastembed_service.model_manager import (
    ModelInferenceError,
    ModelManager,
    ModelManagerError,
    ModelRecord,
    ModelInputTooLong,
)
from fastembed_service.observability import log_embedding


class DownloadRequest(BaseModel):
    model_name: str


class EmbeddingContext(BaseModel):
    embedding_request_id: str
    generation_id: str
    bulk_job_id: str | None = None
    bulk_run_number: int | None = None
    bulk_item_id: int | None = None
    message_id: str | None = None
    workflow_id: str | None = None
    workflow_run_id: str | None = None
    activity_id: str | None = None
    activity_attempt: int | None = None
    file_path: str
    chunk_index: int
    chunk_count: int | None = None


class EmbedRequest(BaseModel):
    input_type: Literal["document", "query"] = "document"
    model_name: str
    texts: list[str]
    dimensions: int
    context: EmbeddingContext
    preparation_id: str | None = None


class EmbedResponse(BaseModel):
    embeddings: list[list[float]]


model_manager = ModelManager(settings.cache_path)
from fastembed_service.downloads import Downloads

downloads = Downloads(model_manager)
runtime_failure: ModelInferenceError | None = None


app = FastAPI(
    title="RokoRAG FastEmbed Service",
    version="0.1.0",
)


@app.get("/health")
def health() -> dict[str, str]:
    if runtime_failure is not None:
        raise HTTPException(status_code=503, detail=str(runtime_failure))
    return {"status": "ok", "device": "cuda" if model_manager.cuda else "cpu"}


concurrency = int(os.environ.get('EMBEDDING_CONCURRENCY', '1'))
if not 1 <= concurrency <= 4:
    raise ValueError('EMBEDDING_CONCURRENCY must be between 1 and 4')
embedding_capacity = BoundedSemaphore(concurrency)


@app.post("/embed", response_model=EmbedResponse)
def embed(request: EmbedRequest) -> EmbedResponse:
    global runtime_failure
    if runtime_failure is not None:
        raise HTTPException(
            status_code=503,
            detail=f"FastEmbed is waiting for service recovery: {runtime_failure}",
            headers={"X-ROKORAG-Embedding-Recovering": "1"},
        )
    if not embedding_capacity.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="Embedding capacity is occupied",
                            headers={"X-ROKORAG-Embedding-Busy": "1"})
    started = time.monotonic()
    try:
        if request.preparation_id and model_manager.preparation(request.model_name).policy.preparation_id != request.preparation_id:
            raise ModelManagerError('Model preparation changed; resolve the policy and retry the document.')
        response = EmbedResponse(
            embeddings=model_manager.embed(
                request.model_name,
                request.texts,
                request.dimensions,
                **({"query": True} if request.input_type == "query" else {}),
            )
        )
        log_embedding(
            "info",
            "fastembed_request_completed",
            context=request.context.model_dump(),
            model_name=request.model_name,
            dimensions=request.dimensions,
            text_count=len(request.texts),
            duration_ms=(time.monotonic() - started) * 1000,
        )
        return response
    except ModelManagerError as error:
        log_embedding(
            "error",
            "fastembed_request_failed",
            context=request.context.model_dump(),
            model_name=request.model_name,
            dimensions=request.dimensions,
            text_count=len(request.texts),
            duration_ms=(time.monotonic() - started) * 1000,
            error=str(error),
        )
        if isinstance(error, ModelInferenceError):
            runtime_failure = error
            raise HTTPException(
                status_code=503,
                detail=str(error),
                headers={"X-ROKORAG-Embedding-Recovering": "1"},
            ) from error
        raise HTTPException(status_code=400, detail=str(error),
            headers={'X-ROKORAG-Embedding-Input': 'too-long'} if isinstance(error, ModelInputTooLong) else None) from error

    finally:
        embedding_capacity.release()


class PrepareRequest(BaseModel):
    model_name: str
    texts: list[str]
    preparation_id: str


@app.post('/preparation/resolve')
def resolve_preparation(request: DownloadRequest):
    try:
        return model_manager.resolve_policy(request.model_name)
    except ModelManagerError as error:
        raise HTTPException(400, str(error)) from error


@app.get('/preparation/{model_name:path}')
def preparation_policy(model_name: str):
    try:
        return model_manager.preparation(model_name).policy.public()
    except ModelManagerError as error:
        raise HTTPException(400, str(error)) from error


@app.post('/prepare-documents')
def prepare_documents(request: PrepareRequest):
    from shared.embedding_policy import EmbeddingPolicyError
    try:
        prepared = model_manager.preparation(request.model_name)
        if request.preparation_id != prepared.policy.preparation_id:
            raise ModelManagerError('Model preparation changed; retry the document.')
        if sum(len(t.encode()) for t in request.texts) > 4 * 1024 * 1024:
            raise ModelManagerError('Preparation request exceeds the 4 MiB text budget.')
        chunks = [{'text': part, 'token_count': prepared.token_count(part)}
                  for text in request.texts for part in prepared.split(text)]
        return {'preparation_id': prepared.policy.preparation_id, 'chunks': chunks}
    except (ModelManagerError, EmbeddingPolicyError) as error:
        raise HTTPException(400, str(error)) from error


@app.post('/preparation/count')
def count_document_tokens(request: PrepareRequest):
    try:
        prepared = model_manager.preparation(request.model_name)
        if prepared.policy.preparation_id != request.preparation_id:
            raise ModelManagerError('Model preparation changed; restart the audit.')
        if sum(len(t.encode()) for t in request.texts) > 4 * 1024 * 1024:
            raise ModelManagerError('Token count request exceeds the 4 MiB text budget.')
        return {'preparation_id': prepared.policy.preparation_id,
                'token_counts': [prepared.token_count(text) for text in request.texts]}
    except ModelManagerError as error:
        raise HTTPException(400, str(error)) from error


@app.get("/models", response_model=list[ModelRecord])
def list_models() -> list[ModelRecord]:
    return model_manager.list_models()


@app.post("/models/download", response_model=ModelRecord)
def download_model(request: DownloadRequest) -> ModelRecord:
    try:
        with downloads.cache_operation(request.model_name):
            return model_manager.download_model(request.model_name)
    except (ValueError, ModelManagerError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/downloads/start")
def start_download(request: DownloadRequest):
    """Start or join the selected wizard transfer without waiting for model readiness."""
    try:
        downloads.start(request.model_name)
        return downloads.status(request.model_name)
    except (ValueError, ModelManagerError) as error:
        raise HTTPException(400, str(error)) from error


@app.post("/downloads/stop")
def stop_download(request: DownloadRequest):
    """Stop a wizard transfer and return its current cleanup state."""
    downloads.stop(request.model_name)
    return download_status(request.model_name)


@app.get("/downloads/{model_name:path}")
def download_status(model_name: str):
    """Return the current transfer snapshot or the model's durable readiness state."""
    try:
        return downloads.status(model_name)
    except ModelManagerError as error:
        raise HTTPException(404, str(error)) from error


@app.get("/models/{model_name:path}", response_model=ModelRecord)
def get_model(model_name: str) -> ModelRecord:
    try:
        return model_manager.get_model(model_name)
    except ModelManagerError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.delete("/models/{model_name:path}")
def delete_model(model_name: str) -> dict[str, str]:
    try:
        with downloads.cache_operation(model_name):
            model_manager.delete_model(model_name)
    except (ValueError, ModelManagerError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"status": "removed", "model_name": model_name}
