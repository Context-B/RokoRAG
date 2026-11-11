# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Authorize the administrator session before using the privileged Agent identity."""
import hashlib
import hmac

import psycopg
from fastapi import HTTPException, Request

from app.core.config import settings


def require_storage_administrator(request: Request) -> None:
    _require_administrator(request)


def require_chat_administrator(request: Request) -> None:
    _require_administrator(request)


def _require_administrator(request: Request) -> None:
    session = request.headers.get('x-rokorag-console-session', '')
    csrf = request.headers.get('x-rokorag-console-csrf', '')
    try:
        with psycopg.connect(settings.database_url, connect_timeout=5, options='-c statement_timeout=5000') as connection:
            row = connection.execute('SELECT roles, csrf_hash FROM admin.console_sessions '
                "WHERE session_hash = %s AND expires_at > now() AND last_seen_at > now()-interval '30 minutes'",
                (hashlib.sha256(session.encode()).hexdigest(),)).fetchone() if session else None
    except psycopg.Error:
        raise HTTPException(503, 'Administrator session verification is unavailable.') from None
    if not row or 'rokorag-admin' not in row[0]:
        raise HTTPException(403, 'A current RokoRAG administrator session is required.')
    if request.method not in {'GET', 'HEAD'} and (not csrf or not hmac.compare_digest(row[1], hashlib.sha256(csrf.encode()).hexdigest())):
        raise HTTPException(403, 'The Console request token is invalid.')
