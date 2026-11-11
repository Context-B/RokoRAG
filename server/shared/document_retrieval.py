# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Bounded indexed-text retrieval contract."""
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field


class DocumentGetInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    document_id: UUID
    cursor: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{43}$')
    max_chars: int = Field(default=16000, ge=1, le=32000, strict=True)


class DocumentSegment(BaseModel):
    chunk_id: UUID
    chunk_index: int
    offset: int
    text: str


class DocumentGetResult(BaseModel):
    request_id: UUID
    document_id: UUID
    name: str
    source_url: str | None = None
    path: str
    ocr_requested: bool | None = None
    segments: list[DocumentSegment] = Field(max_length=100)
    next_cursor: str | None = None
    subject_verified: bool
