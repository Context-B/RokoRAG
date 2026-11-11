# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""HTTP error helpers shared by independently packaged services."""
from email.utils import parsedate_to_datetime


def retry_after(value):
    if not isinstance(value, str) or not value or len(value) > 128 or '\r' in value or '\n' in value:
        return None
    if value.isascii() and value.isdigit():
        return value
    try:
        parsedate_to_datetime(value)
        return value
    except (ValueError, TypeError, OverflowError):
        return None
