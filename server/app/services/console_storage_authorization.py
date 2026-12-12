"""Protect backend operations with Console sessions stored in PostgreSQL.

The administrator dependencies check roles and CSRF, attach the audit context,
and record denials. A stale role snapshot requests revalidation before dispatch.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import hashlib
import hmac

import psycopg
from shared.permissions import PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE
from fastapi import HTTPException, Request

from app.core.config import settings
from shared.console_request_context import REVALIDATE_HEADER
from shared.audit_context import AuditContext
from uuid import UUID, uuid4
from shared.audit_operations import record_sync


def require_storage_administrator(request: Request) -> AuditContext:
    """Return an audited indexing-admin identity for this HTTP request or deny access."""
    return _require_administrator(request, INDEXING_ADMIN_ROLE)


def require_chat_administrator(request: Request) -> AuditContext:
    """Return an audited pipeline-admin identity for this HTTP request or deny access."""
    return _require_administrator(request, PIPELINE_ADMIN_ROLE)


def _require_administrator(request: Request, role: str) -> AuditContext:
    """Return the request audit context after session, role and mutation-token checks."""
    session = request.headers.get('x-rokorag-console-session', '')
    csrf = request.headers.get('x-rokorag-console-csrf', '')
    if not session:
        record_sync(AuditContext.unavailable(), 'access.denied', 'denied', 'ADMINISTRATOR_REQUIRED', required=False)
        raise HTTPException(403, 'A current session with the required application role is required.')
    try:
        with psycopg.connect(settings.database_url, connect_timeout=5, options='-c statement_timeout=5000') as connection:
            row = connection.execute('SELECT CASE WHEN authorization_expires_at > now() THEN roles END, csrf_hash, identity_issuer, subject, username, audit_session_id FROM admin.console_sessions '
                "WHERE session_hash = %s AND expires_at > now() AND last_seen_at > now()-interval '30 minutes'",
                (hashlib.sha256(session.encode()).hexdigest(),)).fetchone()
    except psycopg.Error:
        raise HTTPException(503, 'Administrator session verification is unavailable.') from None
    # A null role snapshot distinguishes a live session due for refresh from
    # an expired login or a current role denial. No operation has started.
    if row and row[0] is None:
        raise HTTPException(403, 'Console authorization needs revalidation.', headers={REVALIDATE_HEADER: '1'})
    if not row or role not in row[0]:
        record_sync(AuditContext.unavailable(), 'access.denied', 'denied', 'ADMINISTRATOR_REQUIRED', required=False)
        raise HTTPException(403, 'A current session with the required application role is required.')
    if request.method not in {'GET', 'HEAD'} and (not csrf or not hmac.compare_digest(row[1], hashlib.sha256(csrf.encode()).hexdigest())):
        context = AuditContext(str(row[2]), str(row[3]), str(row[4]), str(row[5]), str(uuid4()))
        record_sync(context, 'access.denied', 'denied', 'INVALID_REQUEST_TOKEN', required=False)
        raise HTTPException(403, 'The Console request token is invalid.')

    operation = request.headers.get('x-rokorag-operation', '')
    try:
        operation = str(UUID(operation)) if operation else str(uuid4())
    except ValueError:
        raise HTTPException(400, 'Invalid operation reference.') from None
    context = AuditContext(str(row[2]), str(row[3]), str(row[4]), str(row[5]), operation)
    request.state.audit_context = context
    return context
