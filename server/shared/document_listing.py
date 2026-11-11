# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Public, metadata-only document listing contract shared by API and MCP."""
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from shared.document_filters import Extensions
from shared.collections import CollectionIds


class DocumentListInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name_contains: str = Field(default='', max_length=512)
    path_prefix: str = Field(default='', max_length=4096)
    limit: int = Field(default=25, ge=1, le=100, strict=True)
    cursor: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{43}$')
    extensions: Extensions = Field(default_factory=list)
    collection_ids: CollectionIds = Field(default_factory=list)

    @field_validator('name_contains')
    @classmethod
    def normalize_name(cls, value):
        if '\x00' in value:
            raise ValueError('NUL is not permitted')
        return value.lower()

    @field_validator('path_prefix')
    @classmethod
    def normalize_path(cls, value):
        if '\x00' in value or '\\' in value or any(p in {'.', '..'} for p in value.split('/')):
            raise ValueError('Use a logical folder path without traversal components')
        return value.rstrip('/').lower()


class ListedDocument(BaseModel):
    collection_id: UUID | None = None
    document_id: UUID
    name: str
    source_url: str | None = None
    path: str
    ocr_requested: bool | None = None


class DocumentListResult(BaseModel):
    request_id: UUID
    results: list[ListedDocument] = Field(max_length=100)
    next_cursor: str | None = None
    subject_verified: bool
