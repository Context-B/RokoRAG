# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Database-owned Claude configuration and a short-lived, non-secret runtime lease."""
from copy import deepcopy
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import time

from shared.chat_providers import public_origin

LEASE_SECONDS = 45


@contextmanager
def configuration_lock(connection):
    # Shared by the one-shot initializer and the continuous trust worker.
    # A session lock works with both autocommit and transactional connections.
    connection.execute('SELECT pg_advisory_lock(746228420)')
    try:
        yield
    finally:
        connection.execute('SELECT pg_advisory_unlock(746228420)')


def resolve(connection, defaults, enabled):
    desired = deepcopy(defaults)
    row = connection.execute(
        "SELECT id, revision, enabled, public_origin FROM ai.chat_clients WHERE provider='claude'"
    ).fetchone()
    # No row (including deletion) means disabled. Existing finalized rows retain
    # their hostname; an unfinished row must never inherit a deployment hostname.
    origin = public_origin(row[3]) if row and row[3] else ''
    desired['claude'].update(mode='native_single_user' if enabled and row and row[2] and origin else 'disabled',
                             issuer=origin)
    if (desired['claude']['mode'] != 'disabled' and desired['mode'] != 'disabled'
            and desired['claude']['port'] == desired['port']):
        raise ValueError('Claude requires a distinct local port')
    identity = (str(row[0]), row[1]) if row else None
    return desired, identity


def publish(path, desired=None, identity=None):
    """Atomic replacement: readers never see a partially written configuration."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = dict(expires=time.time() + LEASE_SECONDS, origin='', identity=identity)
    if desired and desired['claude']['mode'] == 'native_single_user':
        data['origin'] = public_origin(desired['claude']['issuer'])
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix='.claude-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream)
        os.chmod(temporary, 0o644)  # Only public configuration, readable by MCP UID.
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_origin(path=None):
    try:
        data = json.loads(Path(path or os.environ['ROKORAG_CLAUDE_RUNTIME_FILE']).read_text(encoding='utf-8'))
        if not time.time() < data['expires'] <= time.time() + LEASE_SECONDS + 5:
            return ''
        return public_origin(data['origin']) if data['origin'] else ''
    except (OSError, ValueError, TypeError, KeyError):
        return ''


def report(connection, identity, ready, message=''):
    if identity:
        connection.execute('''UPDATE ai.chat_clients SET runtime_revision=%s,
            runtime_heartbeat=now(), runtime_message=%s WHERE id=%s AND revision=%s''',
            (identity[1] if ready else None, message, *identity))
