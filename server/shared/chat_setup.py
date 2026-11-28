"""Persist revision-bound verification evidence for remote chat setup.

SetupStore advances attempts and observe records authenticated tool and browser
activity in PostgreSQL. The store hashes tokens and document identifiers.
"""
import hashlib
import json
import logging
from datetime import datetime, timezone
from uuid import uuid4
from shared.chat_clients import ChatClientStore


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class SetupStore(ChatClientStore):
    def get_setup(self, row):
        result = self.query('SELECT * FROM ai.chat_setup WHERE client_id=%s AND revision=%s', (row['id'], row['revision']))
        return result[0] if result else None

    def begin(self, row, phase):
        return self.query('''INSERT INTO ai.chat_setup(client_id,revision,attempt,challenge,phase)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(client_id) DO UPDATE SET
            revision=excluded.revision,attempt=excluded.attempt,challenge=excluded.challenge,
            phase=excluded.phase,status='pending',checks='[]',events='{}',oauth_client=NULL,
            token_hash=NULL,document_hash=NULL,updated_at=now() RETURNING *''',
            (row['id'], row['revision'], str(uuid4()), str(uuid4()), phase))[0]

    def finish_probe(self, setup, checks, success):
        self.query('''UPDATE ai.chat_setup s SET checks=%s::jsonb,status=%s,updated_at=now()
            FROM ai.chat_clients c WHERE s.client_id=c.id AND s.client_id=%s AND s.attempt=%s
            AND s.revision=c.revision''', (json.dumps(checks), 'verified' if success else 'failed',
                                          setup['client_id'], setup['attempt']), fetch=False)

    def begin_authorization(self, row, *, resume=False):
        if resume:
            # Atomic and idempotent: opening another tab must not clear live evidence.
            return self.query('''UPDATE ai.chat_setup SET phase='authorize',updated_at=now()
                WHERE client_id=%s AND revision=%s AND phase='address' AND status='verified'
                RETURNING *''', (row['id'], row['revision']))
        return self.query('''UPDATE ai.chat_setup SET phase='authorize',status='verified',events='{}',
            oauth_client=NULL,token_hash=NULL,document_hash=NULL,attempt=%s,updated_at=now()
            WHERE client_id=%s AND revision=%s AND status IN ('verified','complete') RETURNING *''',
            (str(uuid4()), row['id'], row['revision']))

    def complete(self, row, attempt):
        """Complete only the submitted attempt if its connection and checks are current."""
        return self.query('''UPDATE ai.chat_setup SET status='complete',phase='test',updated_at=now()
            WHERE client_id=%s AND revision=%s AND attempt=%s AND events ?& ARRAY['search','source','document']
            AND (events ? 'token' OR events ? 'activity_confirmed') AND status='verified'
            AND revision=(SELECT revision FROM ai.chat_clients WHERE id=%s AND enabled) RETURNING *''',
            (row['id'], row['revision'], attempt, row['id']))

    def activity_attempts(self, provider):
        return self.query('''SELECT s.attempt FROM ai.chat_setup s JOIN ai.chat_clients c ON c.id=s.client_id
            WHERE c.provider=%s AND c.enabled AND s.revision=c.revision
            AND s.phase IN ('authorize','test') AND s.status='verified' ''', (provider,))

    def record_activity(self, attempt, token, operation, provider='claude'):
        # Called only after successful authenticated wire requests. First candidate wins
        # until accepted/rejected, so polling cannot replace the event being confirmed.
        return self.query('''UPDATE ai.chat_setup s SET events=events || jsonb_build_object('activity',
            jsonb_build_object('id',%s::text,'operation',%s::text,'at',now(),'token_hash',%s::text)),updated_at=now()
            FROM ai.chat_clients c WHERE s.client_id=c.id AND c.provider=%s AND c.enabled
            AND s.revision=c.revision AND s.attempt=%s AND s.status='verified'
            AND s.phase IN ('authorize','test') AND NOT s.events ? 'activity'
            AND s.token_hash IS DISTINCT FROM %s RETURNING s.attempt''',
            (str(uuid4()), operation, digest(token), provider, attempt, digest(token)))

    def decide_activity(self, row, attempt, event, accept):
        # Repeating an accepted confirmation is harmless. Rejected/stale event IDs
        # cannot approve the next candidate, even in another tab.
        if accept:
            changed = self.query('''UPDATE ai.chat_setup s SET
                token_hash=events->'activity'->>'token_hash',
                oauth_client=NULL,document_hash=NULL,
                events=(events - ARRAY['activity','token','refresh','search','source','document','oauth_error','_documents']) ||
                    COALESCE(events->'activity'->'evidence','{}'::jsonb) ||
                    jsonb_build_object('_documents',COALESCE(events->'activity'->'documents','[]'::jsonb),
                        'activity_confirmed',(events->'activity')-ARRAY['token_hash','evidence','documents']),
                updated_at=now()
                FROM ai.chat_clients c WHERE s.client_id=c.id AND c.enabled AND s.revision=c.revision
                AND s.client_id=%s AND s.revision=%s AND s.attempt=%s AND s.status='verified'
                AND events->'activity'->>'id'=%s
                RETURNING s.attempt''', (row['id'], row['revision'], attempt, event))
            return changed or self.query('''SELECT s.attempt FROM ai.chat_setup s
                JOIN ai.chat_clients c ON c.id=s.client_id WHERE c.enabled AND s.revision=c.revision
                AND s.client_id=%s AND s.revision=%s AND s.attempt=%s AND s.status='verified'
                AND events->'activity_confirmed'->>'id'=%s''', (row['id'], row['revision'], attempt, event))
        return self.query('''UPDATE ai.chat_setup s SET events=events-'activity',updated_at=now()
            FROM ai.chat_clients c WHERE s.client_id=c.id AND c.enabled AND s.revision=c.revision
            AND s.client_id=%s AND s.revision=%s AND s.attempt=%s AND s.status='verified'
            AND events->'activity'->>'id'=%s RETURNING s.attempt''',
            (row['id'], row['revision'], attempt, event))


def connection_verified(setup):
    events = (setup or {}).get('events', {})
    return bool(events.get('token') or events.get('activity_confirmed'))


def observation_attempts(provider, local_client='claude'):
    """Snapshot before work starts; a late result cannot attach to a new attempt."""
    if provider == 'direct':
        try:
            from shared.local_claude import LocalClaudeStore, LocalChatgptStore
            store = LocalChatgptStore() if local_client == 'chatgpt' else LocalClaudeStore()
            return [str(r['attempt']) for r in store.active()]
        except Exception:
            logging.getLogger(__name__).warning('Local setup snapshot unavailable', exc_info=True)
            return []
    if provider not in {'claude', 'openai'}:
        return []
    try:
        return [str(row['attempt']) for row in SetupStore().activity_attempts(provider)]
    except Exception:
        logging.getLogger(__name__).warning('Setup observation snapshot unavailable', exc_info=True)
        return []


def citation_documents(result):
    """Only returned original-document links count, never arbitrary query/body data."""
    values = result.get('results', [result]) if isinstance(result, dict) else getattr(result, 'results', [result])
    found = []
    # A listing can return up to 100 results, any of which may be opened.
    for item in values[:100]:
        source = item.get('source', item) if isinstance(item, dict) else getattr(item, 'source', item)
        url = source.get('source_url') if isinstance(source, dict) else getattr(source, 'source_url', None)
        identifier = item.get('document_id') if isinstance(item, dict) else getattr(item, 'document_id', None)
        if url and identifier:
            found.append(str(identifier))
    return found


def request_evidence(setup, event, token, document, documents):
    """Build bounded evidence without exposing document identifiers or bearer tokens."""
    events = setup.get('events', {})
    candidate = events.get('activity')
    pending = False
    if event in {'search', 'source'}:
        if not token:
            return None
        fingerprint = digest(token)
        if setup.get('token_hash') != fingerprint:
            if candidate and candidate['token_hash'] != fingerprint:
                return None
            pending = True
            candidate = dict(candidate or {'id': str(uuid4()), 'operation': 'tools/call',
                             'at': datetime.now(timezone.utc).isoformat(), 'token_hash': fingerprint})
    elif event == 'document':
        if not document:
            return None
        fingerprint = digest(document)
        if fingerprint not in events.get('_documents', []) and fingerprint != setup.get('document_hash'):
            if not candidate or fingerprint not in candidate.get('documents', []):
                return None
            pending = True
            candidate = dict(candidate)
    else:
        return None
    recorded = dict(candidate.get('evidence', {})) if pending else {}
    recorded[event] = {'message': 'Observed successfully', 'at': datetime.now(timezone.utc).isoformat()}
    known = list(candidate.get('documents', [])) if pending else list(events.get('_documents', []))
    if event in {'search', 'source'}:
        new = documents or ([document] if document else [])
        # Keep a bounded recent history so an earlier search link still qualifies.
        known = list(dict.fromkeys([digest(str(value)) for value in new[:100]] + known))[:100]
        if event == 'source' or documents:
            recorded['source'] = {'message': 'Original-document link returned', 'at': recorded[event]['at']}
    if pending:
        candidate.update(evidence=recorded, documents=known)
        return {'activity': candidate}
    return {**recorded, '_documents': known}


def observe(provider, event, *, client=None, token=None, document=None, documents=None, detail=None, attempts=None, local_client='claude'):
    """Best-effort telemetry cannot break MCP traffic; all updates bind to the active revision."""
    if provider == 'direct':
        try:
            from shared.local_claude import LocalClaudeStore, LocalChatgptStore
            store = LocalChatgptStore() if local_client == 'chatgpt' else LocalClaudeStore()
            for attempt in attempts or []:
                store.record(attempt, event, token=token, document=document,
                    documents=documents or ([document] if event == 'source' and document else []))
        except Exception:
            logging.getLogger(__name__).warning('Local setup observation unavailable', exc_info=True)
        return
    if provider not in {'claude', 'openai'}:
        return
    try:
        store = SetupStore()
        rows = store.query('''SELECT s.* FROM ai.chat_setup s JOIN ai.chat_clients c ON c.id=s.client_id
            WHERE c.provider=%s AND c.enabled AND s.revision=c.revision
            AND s.phase IN ('authorize','test') AND s.status='verified' ''', (provider,))
        for setup in rows:
            if attempts is not None and str(setup['attempt']) not in attempts:
                continue
            if event in {'search', 'source', 'document'}:
                delta = request_evidence(setup, event, token, document, documents or [])
                if delta:
                    candidate = setup.get('events', {}).get('activity')
                    store.query('''UPDATE ai.chat_setup SET events=events || %s::jsonb,updated_at=now()
                        WHERE client_id=%s AND attempt=%s AND status='verified'
                        AND token_hash IS NOT DISTINCT FROM %s
                        AND events->'activity' IS NOT DISTINCT FROM %s::jsonb
                        AND revision=(SELECT revision FROM ai.chat_clients WHERE id=%s)''',
                        (json.dumps(delta), setup['client_id'], setup['attempt'], setup['token_hash'],
                         json.dumps(candidate) if candidate else None, setup['client_id']), fetch=False)
                continue
            bound = setup['oauth_client']
            changes = {}
            if event in {'register', 'authorize'}:
                if setup.get('events', {}).get('activity_confirmed') or not client or (bound and bound != client):
                    continue
                changes['oauth_client'] = client
            elif event in {'token', 'refresh', 'oauth_error'}:
                if not client or bound != client:
                    continue
                if event == 'refresh' and not setup.get('token_hash'):
                    continue
                if token:
                    changes['token_hash'] = digest(token)
            elif event not in {'discovery', 'approval', 'registration_error', 'discovery_error'}:
                continue
            # Only fixed diagnostics reach this column, never request/response bodies.
            value = detail or 'Observed successfully'
            assignments = ','.join(f'{name}=%s' for name in changes)
            source_events = "(events-'activity')" if event in {'token', 'refresh'} else 'events'
            store.query('UPDATE ai.chat_setup SET events=' + source_events + ''' || jsonb_build_object(%s::text,
                jsonb_build_object('message',%s::text,'at',now())) ''' +
                (',' + assignments if assignments else '') + ''' WHERE client_id=%s AND attempt=%s
                AND status='verified' AND oauth_client IS NOT DISTINCT FROM %s
                AND token_hash IS NOT DISTINCT FROM %s AND document_hash IS NOT DISTINCT FROM %s
                AND revision=(SELECT revision FROM ai.chat_clients WHERE id=%s)''',
                (event, value, *changes.values(), setup['client_id'], setup['attempt'], bound,
                 setup['token_hash'], setup['document_hash'], setup['client_id']), fetch=False)
    except Exception:
        logging.getLogger(__name__).warning('Setup observation unavailable for %s', event, exc_info=True)


def tunnel_ready(row):
    return bool(row.get('enabled') and row.get('manager_current') and row.get('state') == 'connected')


def observe_oauth(provider, operation, body, status, value):
    """Observe validated Native responses in the backend, never in the public MCP container."""
    if provider not in {'claude', 'openai'}:
        return
    from urllib.parse import parse_qs
    from shared.oauth_diagnostics import error_code
    fields = parse_qs(body.decode('utf-8', errors='replace')) if operation in {'authorize', 'token'} else {}
    client = fields.get('client_id', [''])[0]
    if operation == 'register' and status == 201:
        observe(provider, 'register', client=value.get('client_id'))
    elif operation == 'authorize':
        observe(provider, 'authorize', client=client)
        if status >= 400:
            observe(provider, 'oauth_error', client=client,
                    detail=f'RokoRAG authorization returned HTTP {status}. Check the authorization page and retry.')
    elif operation == 'token' and status == 200 and value.get('access_token'):
        event = {'authorization_code': 'token', 'refresh_token': 'refresh'}.get(fields.get('grant_type', [''])[0])
        if event:
            observe(provider, event, client=client, token=value['access_token'])
    elif operation == 'token' and status >= 400:
        observe(provider, 'oauth_error', client=client,
                detail=f'RokoRAG rejected the token exchange: HTTP {status}, {error_code(value)}. Restart authorization.')
    elif operation == 'resource' and status == 200:
        observe(provider, 'discovery')
    elif operation in {'register', 'resource', 'metadata'} and status >= 400:
        observe(provider, 'registration_error' if operation == 'register' else 'discovery_error',
                detail=f'RokoRAG {operation} returned HTTP {status}, {error_code(value)}. This request may precede client identification.')


def allowed_step(row, setup):
    if setup and setup['revision'] != row.get('revision'):
        setup = None
    if not row or not tunnel_ready(row):
        return 1
    if not row.get('runtime_ready') or not setup or setup['status'] not in {'verified', 'complete'}:
        return 2
    if not connection_verified(setup):
        return 3
    return 4
