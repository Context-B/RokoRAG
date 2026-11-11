# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Validated settings shared by deployment and indexing workers."""
import json
import os
from pathlib import Path
from functools import lru_cache


def validate_scan_settings(config):
    result = dict(config)
    for key, default in (('scan_max_attempts', 3), ('scan_response_timeout_seconds', 30)):
        value = result.setdefault(key, default)
        if type(value) is not int or value < 1:
            raise ValueError(f'{key} must be a positive integer')
    return result


@lru_cache(maxsize=1)
def indexing_config():
    path = Path(os.environ.get('ROKORAG_INDEXING_CONFIG', Path(__file__).resolve().parents[1] / 'deployment/indexing.json'))
    return validate_scan_settings(json.loads(path.read_text()))
