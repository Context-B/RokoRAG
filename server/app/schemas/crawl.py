# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from pydantic import BaseModel, Field
from uuid import UUID


class MountIdentityRequest(BaseModel):
    source_id: UUID
    relative_path: str


class MountIdentityResponse(BaseModel):
    relative_path: str
    runtime_path: str
    device_id: str
    directory_id: str


class AvailableFolderResponse(BaseModel):
    relative_path: str


class StorageSourceResponse(BaseModel):
    source_id: UUID
    display_name: str
    source_type: str
    source_location: str | None = None
    watched_folder_count: int
    health_status: str
    health_message: str | None = None
    lifecycle: str | None = None
    revision: int = 0
    is_native: bool = False
    can_browse: bool = True
    probe_message: str = ''
    probe_succeeded: bool | None = None
    credentials_required: bool = False


class StorageSourceCreateRequest(BaseModel):
    display_name: str
    source_type: str
    source_location: str
    auth_mode: str
    secret_reference: str | None = None


class StorageSourceActionRequest(BaseModel):
    revision: int = Field(ge=0)
    credentials_authorized: bool = False


class StorageSourceUpdateRequest(StorageSourceCreateRequest):
    revision: int = Field(ge=0)
