# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Request-local Console credentials forwarded only to its backend storage API."""
from contextvars import ContextVar

console_storage_headers: ContextVar[dict[str, str]] = ContextVar('console_storage_headers', default={})
