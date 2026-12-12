"""Share Console request credentials and the backend revalidation header.

Middleware binds console_storage_headers per request. Importing performs no I/O.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from contextvars import ContextVar

console_storage_headers: ContextVar[dict[str, str]] = ContextVar('console_storage_headers', default={})

REVALIDATE_HEADER = "X-RokoRAG-Revalidate-Session"
