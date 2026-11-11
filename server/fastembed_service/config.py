# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Settings:
    cache_path: str


settings = Settings(
    cache_path=os.environ.get("FASTEMBED_CACHE_PATH", "/var/lib/rokorag/fastembed"),
)
