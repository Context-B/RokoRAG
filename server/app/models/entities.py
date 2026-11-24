# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID
from shared.embedding_defaults import default_embedding_batch_size


@dataclass(slots=True)
class Setting:
    key: str
    value: str
    updated_at: datetime | None = None


@dataclass(slots=True)
class AdminUser:
    id: UUID | None
    username: str
    password_hash: str
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class FolderScope:
    id: UUID | None
    folder_path: str
    source_id: UUID | None = None
    relative_path: str | None = None
    filesystem_device_id: str | None = None
    filesystem_directory_id: str | None = None
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class StorageSource:
    id: UUID | None
    display_name: str
    source_type: str
    runtime_path: str
    source_location: str | None = None
    auth_mode: str = "none"
    secret_reference: str | None = None
    is_active: bool = True
    health_status: str = "unknown"
    health_message: str | None = None
    last_checked_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class FilePattern:
    id: UUID | None
    folder_id: UUID
    pattern: str
    pattern_type: str = "include"
    enabled: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class Document:
    id: UUID | None
    folder_id: UUID | None
    file_path: str
    file_name: str
    file_hash: str | None = None
    file_size: int | None = None
    mime_type: str | None = None
    status: str = "pending"
    last_seen_at: datetime | None = None
    processed_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class DocumentChunk:
    id: UUID | None
    document_id: UUID
    chunk_index: int
    chunk_text: str
    embedding: list[float] | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class ModelConfig:
    id: UUID | None
    config_name: str
    model_role: str
    provider: str
    model_name: str
    model_url: str | None = None
    vector_dimensions: int | None = None
    params: dict | None = None
    auth_key_encrypted: str | None = None
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class BifrostModelConfig:
    id: UUID | None
    model_name: str
    provider: str
    provider_model_name: str
    api_base_url: str | None = None
    auth_key_encrypted: str | None = None
    bifrost_params: dict | None = None
    model_info: dict | None = None
    is_active: bool = True
    synced_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class EmbeddingProfile:
    id: UUID | None
    profile_name: str
    route_type: str
    vector_dimensions: int
    embedding_batch_size: int | None = None
    bifrost_model_id: str | None = None
    fastembed_model_name: str | None = None
    is_default: bool = False
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None

    chunk_chars: int | None = None
    chunk_target_tokens: int = 400

    def __post_init__(self) -> None:
        if self.embedding_batch_size is None:
            self.embedding_batch_size = default_embedding_batch_size(self.route_type)


@dataclass(slots=True)
class ParserConfig:
    id: UUID | None
    parser_name: str
    provider: str
    model_name: str | None = None
    model_url: str | None = None
    auth_key_encrypted: str | None = None
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class DocumentClassification:
    id: UUID | None
    document_id: UUID
    classification_type: str
    classification_value: str
    confidence: float | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class ProcessingEvent:
    id: UUID | None
    document_id: UUID | None
    event_type: str
    details: dict
    created_at: datetime | None = None
