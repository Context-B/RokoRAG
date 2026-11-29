"""Track desktop setup in PostgreSQL through LocalClaudeStore and LocalChatgptStore.

Both stores validate authenticated evidence with Native and bind it to a setup attempt.
"""
from datetime import datetime, timezone
import hashlib
import json
from uuid import NAMESPACE_URL, uuid4, uuid5
import psycopg
from psycopg.rows import dict_row
from shared.model_sources import ModelSourceStore, ModelSourceError


def local_integrations(clients, client):
    from shared.direct_mcp import callback_matches
    callback = 'http://127.0.0.1:1/rokorag/' + client + '/callback'
    return [item for item in clients if any(callback_matches(callback, uri, True) for uri in item['redirectUris'])]


def fingerprint(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


def windows_subject(token):
    if not token:
        return None
    from app.services.native_storage_service import NativeStorageService
    result = NativeStorageService().request('POST', '/chat/direct/validate',
        {'token': token, 'includeWindowsIdentity': True})
    return result.get('windowsSid') if result.get('active') is True else None


class LocalDesktopStore(ModelSourceStore):
    table = 'ai.local_claude_setup'
    client = 'claude'

    @staticmethod
    def initial_package_id(endpoint):
        """Allocate a new installation identity when the desktop setup is saved."""
        return uuid4()

    def manage(self, action, installation_id, revision):
        if action not in {'remove', 'revoke', 'disable', 'enable'}:
            raise ValueError('Unknown connection action.')
        try:
            with psycopg.connect(self.database_url, row_factory=dict_row) as connection:
                direct = connection.execute('SELECT * FROM ai.direct_mcp WHERE singleton FOR UPDATE').fetchone()
                row = connection.execute(f'SELECT * FROM {self.table} WHERE singleton FOR UPDATE').fetchone()
                if not row or str(row['installation_id']) != installation_id or direct['revision'] != revision:
                    raise ValueError('This connection changed. Reload Chat clients and try again.')
                clients = direct['clients']
                selected = local_integrations(clients, self.client)
                # Never remove a manually combined integration belonging to another client.
                for item in selected:
                    if any(not local_integrations([{**item, 'redirectUris': [uri]}], self.client) for uri in item['redirectUris']):
                        raise ValueError('This integration contains callbacks for other clients. Separate them in Direct HTTPS settings before managing this connection.')
                if not selected and action != 'remove':
                    raise ValueError('Complete local connection setup before managing access.')
                if action == 'remove':
                    clients = [item for item in clients if item not in selected]
                else:
                    for item in selected:
                        item['generation'] = uuid4().hex
                        if action in {'disable', 'enable'}:
                            item['enabled'] = action == 'enable'
                if selected:
                    connection.execute('''UPDATE ai.direct_mcp SET clients=%s::jsonb,revision=revision+1,
                        runtime_revision=NULL,runtime_message='' WHERE singleton''', (json.dumps(clients),))
                    # The other client's configuration and verification remain valid.
                    for table in ('ai.local_claude_setup', 'ai.local_chatgpt_setup'):
                        connection.execute(f'UPDATE {table} SET revision=%s WHERE singleton AND revision=%s', (revision + 1, revision))
                if action == 'remove':
                    connection.execute(f'DELETE FROM {self.table} WHERE singleton')
                elif action in {'revoke', 'enable'}:
                    connection.execute(f'''UPDATE {self.table} SET attempt=%s,phase=3,events='{{}}',
                        subject=NULL,complete=false,updated_at=now() WHERE singleton''', (str(uuid4()),))
        except psycopg.Error as error:
            raise ModelSourceError('Unable to change the local connection. No database changes were committed. Retry when the database is available.') from error

    def get(self):
        rows = self.query(f'SELECT * FROM {self.table} WHERE singleton')
        return rows[0] if rows else None

    def ensure(self, name, revision, endpoint):
        name = name.strip()
        if not 1 <= len(name) <= 120:
            raise ValueError('Enter a connection name of 1–120 characters.')
        self.query(f'''INSERT INTO {self.table}(installation_id,name,revision,endpoint,attempt)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(singleton) DO NOTHING''',
            (str(self.initial_package_id(endpoint)), name, revision, endpoint, str(uuid4())), fetch=False)
        self.query(f'''UPDATE {self.table} SET revision=%s,endpoint=%s,attempt=%s,
            phase=1,events='{{}}',subject=NULL,complete=false,updated_at=now()
            WHERE singleton AND (revision<>%s OR endpoint<>%s)''',
            (revision, endpoint, str(uuid4()), revision, endpoint), fetch=False)
        self.query(f'UPDATE {self.table} SET name=%s WHERE singleton', (name,), fetch=False)
        return self.get()

    def active(self):
        from shared.direct_mcp import origin
        return self.query(f'''SELECT s.* FROM {self.table} s, ai.direct_mcp d
            WHERE s.singleton AND d.singleton AND d.enabled AND d.revision=s.revision
            AND s.endpoint=%s AND s.phase>=3 AND NOT s.complete''', (origin()+'/mcp',))

    def transition(self, row, phase, *, subject=None, complete=False, citations_skipped=False):
        # Every action is bound to the rendered attempt and current configuration.
        changed = self.query(f'''UPDATE {self.table} SET phase=%s,
            subject=COALESCE(%s,subject),complete=%s,
            events=events || %s::jsonb,updated_at=now()
            WHERE singleton AND attempt=%s AND revision=%s
            AND revision=(SELECT revision FROM ai.direct_mcp WHERE singleton) RETURNING phase''',
            (phase, subject, complete, json.dumps({'citations_skipped': True} if citations_skipped else {}), row['attempt'], row['revision']))
        if not changed:
            raise ValueError('Settings changed. Reload local setup and retry.')

    def restart(self, row):
        self.query(f'''UPDATE {self.table} SET attempt=%s,phase=3,events='{{}}',
            subject=NULL,complete=false,updated_at=now() WHERE singleton AND attempt=%s''',
            (str(uuid4()), row['attempt']), fetch=False)

    def record(self, attempt, event, *, token=None, document=None, documents=()):
        """Save authenticated activity or a correlated delivery for the active attempt.

        A search can be the very request the user confirms. Keep its evidence with
        that candidate identity. Concurrent tool calls must merge their observations.
        """
        subject = windows_subject(token) if token else None
        while True:
            row = next((r for r in self.active() if str(r['attempt']) == str(attempt)), None)
            if not row:
                return
            events = dict(row['events'])
            candidate = events.get('activity', {})
            expected_subject = row['subject'] or candidate.get('subject')
            if event == 'document':
                if not expected_subject or fingerprint(document) not in events.get('documents', []):
                    return
            elif event in ('activity', 'search', 'source'):
                if not subject or (expected_subject and expected_subject != subject):
                    return
                if not candidate:
                    events['activity'] = {'id': str(uuid4()), 'subject': subject}
                    events['activity_time'] = {'at': datetime.now(timezone.utc).isoformat()}
                elif event == 'activity':
                    return
                if event != 'activity':
                    # Match the maximum document history kept by the other setup wizards.
                    known = [fingerprint(d) for d in documents[:100]] + events.get('documents', [])
                    events['documents'] = list(dict.fromkeys(known))[:100]
            else:
                return
            saved = self.query(f'''UPDATE {self.table} SET events=%s::jsonb ||
                jsonb_build_object(%s::text,jsonb_build_object('at',now())) ,updated_at=now()
                WHERE singleton AND NOT complete AND attempt=%s AND revision=%s AND events=%s::jsonb
                AND revision=(SELECT revision FROM ai.direct_mcp WHERE singleton AND enabled)
                RETURNING attempt''',
                (json.dumps(events), 'activity_time' if event == 'activity' else event,
                 attempt, row['revision'], json.dumps(row['events'])))
            if saved:
                return


class LocalClaudeStore(LocalDesktopStore):
    @staticmethod
    def initial_package_id(endpoint):
        """Identify first-time downloads for this endpoint before setup creates its row."""
        return uuid5(NAMESPACE_URL, endpoint)


class LocalChatgptStore(LocalDesktopStore):
    table = 'ai.local_chatgpt_setup'
    client = 'chatgpt'
