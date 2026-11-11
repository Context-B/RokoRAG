# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from pathlib import Path
import json
import os
from functools import lru_cache


RESERVED_CONTROL_FILENAMES = frozenset({".vfi-root"})


def parse_exclude_patterns(value: str) -> tuple[str, ...]:
    patterns = json.loads(value)
    if not isinstance(patterns, list) or any(not isinstance(p, str) or not p.strip() for p in patterns):
        raise ValueError('Exclusions must be a JSON array of non-empty glob strings')
    return tuple(patterns)


@lru_cache(maxsize=1)
def global_exclude_patterns() -> tuple[str, ...]:
    path = Path(os.environ.get('ROKORAG_INDEXING_CONFIG', Path(__file__).resolve().parents[1] / 'deployment/indexing.json'))
    return parse_exclude_patterns(json.dumps(json.loads(path.read_text())['exclude_patterns']))


def is_reserved_control_file(path: str | Path) -> bool:
    """Return whether a path is application metadata, never indexable content."""
    return Path(path).name.casefold() in RESERVED_CONTROL_FILENAMES
