"""Administrator-approved direct MCP clients and a fail-closed runtime lease."""
import ipaddress
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit
from uuid import UUID
from shared.model_sources import ModelSourceStore
from shared.source_documents import https_origin


def callback(value):
    value = value.strip()
    uri = urlsplit(value)
    uri.port  # Reject malformed or out-of-range ports even for DNS hostnames.
    try:
        loopback = ipaddress.ip_address(uri.hostname or '').is_loopback
    except ValueError:
        loopback = False
    if (len(value) > 2048 or not uri.hostname or uri.username is not None or uri.password is not None
            or uri.query or uri.fragment or any(c.isspace() or ord(c) < 32 for c in value)
            or uri.scheme not in ({'https', 'http'} if loopback else {'https'})):
        raise ValueError('Callbacks must be HTTPS URLs, or HTTP URLs at explicit loopback IP addresses, without credentials, query or fragment.')
    return value


def callback_matches(approved, actual, allow_variable_port=False):
    try:
        a, b = urlsplit(callback(approved)), urlsplit(callback(actual))
        if approved == actual:
            return True
        if not allow_variable_port:
            return False
        return (ipaddress.ip_address(a.hostname).is_loopback and a.scheme == b.scheme
                and a.hostname == b.hostname and a.path == b.path)
    except ValueError:
        return False


def origin():
    value = https_origin(os.environ.get('ROKORAG_DIRECT_ORIGIN', ''))
    if urlsplit(value).port not in (None, 443):
        raise ValueError('Direct MCP requires the configured HTTPS gateway on port 443.')
    return value


class DirectMcpStore(ModelSourceStore):
    def get(self):
        row = self.query('SELECT * FROM ai.direct_mcp WHERE singleton')[0]
        row['ready'] = row['runtime_revision'] == row['revision'] and row['runtime_heartbeat'] is not None and time.time() - row['runtime_heartbeat'].timestamp() < 45
        return row

    def save(self, enabled, clients, revision):
        if type(enabled) is not bool or len(clients) > 32:
            raise ValueError('At most 32 approved clients are supported.')
        ids, redirects = set(), set()
        for item in clients:
            item['id'] = UUID(item['id']).hex
            item['generation'] = UUID(item['generation']).hex
            item['name'] = item['name'].strip()
            item['entraClientId'] = str(UUID(item['entraClientId'])) if item.get('entraClientId') else ''
            if type(item.get('allowVariableLoopbackPort', False)) is not bool:
                raise ValueError('Invalid loopback port setting.')
            if item['id'] in ids or not 1 <= len(item['name']) <= 100 or type(item['enabled']) is not bool:
                raise ValueError('Each client needs a unique ID and a name of 1–100 characters.')
            ids.add(item['id'])
            if not 1 <= len(item['redirectUris']) <= 8:
                raise ValueError('Enter between 1 and 8 callback addresses per client.')
            item['redirectUris'] = [callback(v) for v in item['redirectUris']]
            for url in item['redirectUris']:
                if any(callback_matches(other, url, True) for other in redirects):
                    raise ValueError('A callback address may belong to only one approved client.')
                redirects.add(url)
        # Revision guard prevents concurrent administrators overwriting changes.
        if len(json.dumps(clients, separators=(',', ':'), sort_keys=True)) > 24000:
            raise ValueError('Approved client settings exceed the 24,000-character limit. Shorten the callback list.')
        rows = self.query('''UPDATE ai.direct_mcp SET enabled=%s, clients=%s::jsonb,
            revision=revision+1, runtime_revision=NULL, runtime_message='' WHERE singleton AND revision=%s RETURNING revision''',
            (enabled, json.dumps(clients), revision))
        if not rows:
            raise ValueError('Settings changed in another session. Refresh and try again.')


def lease_path():
    return Path(os.environ.get('ROKORAG_DIRECT_RUNTIME_FILE', '/run/rokorag-chat/direct.json'))


def read_lease():
    try:
        value = json.loads(lease_path().read_text())
        if time.time() < value['expires'] <= time.time() + 50:
            return value
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def active_configuration():
    row = DirectMcpStore().get()
    lease = read_lease()
    if not row['enabled']:
        raise ValueError('Direct MCP access is disabled.')
    if not row['ready'] or lease.get('revision') != row['revision'] or lease.get('origin') != origin():
        raise ValueError('Direct MCP configuration is not ready. Check Native version and connectivity.')
    return row


def resolve(connection, defaults, enabled):
    row = connection.execute('SELECT enabled,clients,revision FROM ai.direct_mcp WHERE singleton').fetchone()
    config = dict(defaults)
    config.update(mode='native_single_user' if enabled and row[0] and config['issuer'] else 'disabled',
                  approvedClients=json.dumps(row[1], separators=(',', ':'), sort_keys=True))
    return config, row[2]


def publish(path, configuration=None, revision=None):
    # Readers must never see a partial lease.
    import tempfile
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = dict(expires=time.time() + 45, origin=configuration['issuer'] if configuration and configuration['mode'] != 'disabled' else '',
                revision=revision)
    data['callbacks'] = approved_callbacks(json.loads(configuration['approvedClients'])) if configuration else []
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix='.direct-')
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream)
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def approved_callbacks(clients):
    return [dict(uri=r, variablePort=c.get('allowVariableLoopbackPort', False))
            for c in clients if c['enabled'] for r in c['redirectUris']]
