# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import hashlib
import re
from pathlib import Path


MODEL_READY_MARKER = ".rokorag-model.json"


def model_cache_directory(cache_root: str | Path, model_name: str) -> Path:
    root = Path(cache_root).resolve()
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", model_name).strip("-")[:48] or "model"
    digest = hashlib.sha256(model_name.encode("utf-8")).hexdigest()[:16]
    return root / f"{slug}-{digest}"


def model_ready_marker(cache_root: str | Path, model_name: str) -> Path:
    return model_cache_directory(cache_root, model_name) / MODEL_READY_MARKER
