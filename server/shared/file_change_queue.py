# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


FileChangeOperation = Literal["create", "update", "delete"]


class FileChangeEvent(BaseModel):
    message_id: UUID = Field(default_factory=uuid4)
    operation: FileChangeOperation
    file_path: str
    folder_id: UUID | None = None
    source_monitor: str
    observed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source_modified_ns: int | None = None
    source_size_bytes: int | None = Field(default=None, ge=0)
    observation_id: str | None = None
    force_reindex: bool = False
