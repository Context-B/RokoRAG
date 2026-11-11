# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Opt-in development search traces. Never pass tokens or HTTP headers here."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import os
from uuid import UUID, uuid4

_context = ContextVar('search_trace', default=None)
logger = logging.getLogger('rokorag.search_trace')


def enabled():
    return os.environ.get('ROKORAG_SEARCH_TRACE', '').lower() in {'1', 'true', 'yes'}


def request_id():
    context = _context.get()
    return context['request_id'] if context else None


@contextmanager
def scope(provider, incoming=None):
    try:
        identifier = str(UUID(incoming)) if isinstance(incoming, str) else str(uuid4())
    except ValueError:
        identifier = str(uuid4())
    state = _context.set({'request_id': identifier, 'provider': provider})
    try:
        yield identifier
    finally:
        _context.reset(state)


def emit(event, **fields):
    if not enabled():
        return
    # JSON escapes embedded newlines. Split large events so Docker does not
    # truncate passages; concatenate payload parts in part order to reconstruct.
    payload = json.dumps(fields, default=str, ensure_ascii=True)
    parts = [payload[i:i + 4000] for i in range(0, len(payload), 4000)]
    for index, part in enumerate(parts):
        logger.warning('SEARCH_TRACE %s', json.dumps({
            **(_context.get() or {}), 'event': event,
            'part': index + 1, 'parts': len(parts), 'payload': part}))


def result(event, value):
    if not enabled():
        return
    emit(event, **{key: item for key, item in value.items() if key != 'results'})
    for rank, hit in enumerate(value.get('results', [])):
        emit(event + '.hit', rank=rank, content_length=len(hit['text']), **hit)
