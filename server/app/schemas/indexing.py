# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from typing import Literal
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class FullScanRequest(BaseModel):
    roots: list[str] = Field(default_factory=list)
    glob_patterns: list[str] = Field(default_factory=lambda: ["*"])


class IndexScopeRequest(BaseModel):
    source_id: UUID | None = None
    folder_id: UUID | None = None
    retry_incomplete: bool = False


class IncrementalScanRequest(BaseModel):
    created_or_updated: list[str] = Field(default_factory=list)
    deleted: list[str] = Field(default_factory=list)


class IndexMessage(BaseModel):
    message_id: UUID | None = None
    operation: Literal["upsert", "delete"]
    source_mode: Literal["full_scan", "incremental"]
    file_path: str
    folder_id: UUID | None = None
    matched_pattern: str | None = None
    source_modified_ns: int | None = None
    force_reindex: bool = False
    note: str | None = None


class UpdateIndexResult(BaseModel):
    task_queue: str
    published: int
    messages: list[IndexMessage] = Field(default_factory=list)


BulkIndexJobStatus = Literal[
    "queued",
    "preparing",
    "running",
    "paused",
    "backoff",
    "cancel_requested",
    "cancelled",
    "completed",
    "failed",
]


class BulkIndexJob(BaseModel):
    phase: str = 'scanning'
    new_files: int = 0
    retry_epoch: int = 0
    retry_incomplete: bool = False
    folder_id: UUID | None = None
    job_id: UUID
    workflow_id: str | None = None
    run_number: int
    mode: Literal["update", "force"]
    status: BulkIndexJobStatus
    discovered: int = 0
    traversal_completed_at: datetime | None = None
    discovery_completed_at: datetime | None = None
    queued: int = 0
    completed: int = 0
    indexed: int = 0
    unchanged: int = 0
    no_text: int = 0
    skipped: int = 0
    unsupported: int = 0
    deleted: int = 0
    failed: int = 0
    error: str | None = None


class BulkIndexFailure(BaseModel):
    item_id: int
    operation: Literal["upsert", "delete"]
    file_path: str
    disposition: Literal["failed", "unsupported"] = "failed"
    error: str


class BulkIndexFailurePage(BaseModel):
    job_id: UUID
    total: int
    limit: int
    offset: int
    items: list[BulkIndexFailure] = Field(default_factory=list)
