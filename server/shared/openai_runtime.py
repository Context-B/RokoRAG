"""Revision-bound ChatGPT Cloudflare configuration and MCP listener lease."""
import json
import os
from pathlib import Path
import tempfile
import time

from shared.chat_clients import CLOUDFLARE_ENDPOINT
from shared.chat_providers import public_origin

LEASE_SECONDS = 45


def resolve(connection, desired, enabled):
    if desired.get('mode') != 'native_single_user':
        desired['mode'] = 'disabled'
        return desired, None
    row = connection.execute(
        "SELECT id,revision,enabled,public_origin FROM ai.chat_clients "
        "WHERE provider='openai' AND credential_endpoint=%s", (CLOUDFLARE_ENDPOINT,)).fetchone()
    if not row:
        desired['mode'] = 'disabled'
        return desired, None
    origin = public_origin(row[3]) if row[3] else ''
    desired['mode'] = 'native_single_user' if enabled and desired['mode'] == 'native_single_user' and row[2] and origin else 'disabled'
    desired['issuer'] = origin or desired['issuer']
    desired['tunnelResource'] = ''
    desired['redirectUri'] = ''
    desired['publicOAuth'] = desired['mode'] != 'disabled'
    return desired, (str(row[0]), row[1])


def publish(path, desired=None, identity=None):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = {'expires': time.time() + LEASE_SECONDS, 'mode': 'waiting', 'origin': '', 'identity': identity}
    if desired and desired['mode'] != 'disabled':
        data['mode'] = 'cloudflare'
        data['origin'] = public_origin(desired['issuer'])
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix='.openai-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream)
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read(path=None):
    try:
        data = json.loads(Path(path or os.environ['ROKORAG_OPENAI_RUNTIME_FILE']).read_text(encoding='utf-8'))
        if not time.time() < data['expires'] <= time.time() + LEASE_SECONDS + 5:
            return {'mode': 'waiting', 'origin': ''}
        if data['mode'] == 'cloudflare' and data['origin']:
            return {'mode': 'cloudflare', 'origin': public_origin(data['origin'])}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {'mode': 'waiting', 'origin': ''}


def report(connection, identity, ready, message=''):
    if identity:
        connection.execute('''UPDATE ai.chat_clients SET runtime_revision=%s,
            runtime_heartbeat=now(),runtime_message=%s WHERE id=%s AND revision=%s''',
            (identity[1] if ready else None, message, *identity))
