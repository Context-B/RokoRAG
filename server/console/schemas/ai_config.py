# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class EmbeddingProfileView:
    profile_name: str
    route_type: str
    model_name: str
    vector_dimensions: int
    is_default: bool
    status: str


@dataclass(slots=True)
class BifrostModelView:
    model_id: str
    model_name: str
    provider: str
    provider_model_name: str
    api_base: str = ""
    api_version: str = ""
    is_active: bool = True


@dataclass(slots=True)
class AiConfigurationView:
    embedding_profiles: list[EmbeddingProfileView] = field(default_factory=list)
    bifrost_models: list[BifrostModelView] = field(default_factory=list)
