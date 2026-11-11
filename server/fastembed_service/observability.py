# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
from collections.abc import Mapping


CORRELATION_FIELDS = (
    "embedding_request_id",
    "generation_id",
    "bulk_job_id",
    "bulk_run_number",
    "bulk_item_id",
    "message_id",
    "workflow_id",
    "workflow_run_id",
    "activity_id",
    "activity_attempt",
    "file_path",
    "chunk_index",
    "chunk_count",
)


def log_embedding(
    level: str,
    event: str,
    *,
    context: Mapping[str, object],
    model_name: str,
    dimensions: int,
    text_count: int,
    duration_ms: float,
    error: str | None = None,
) -> None:
    payload: dict[str, object] = {
        "level": level,
        "event": event,
        **{key: context.get(key) for key in CORRELATION_FIELDS},
        "model_name": model_name,
        "dimensions": dimensions,
        "text_count": text_count,
        "duration_ms": round(duration_ms, 3),
    }
    if error is not None:
        payload["error"] = error
    print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
