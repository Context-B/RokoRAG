# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Non-secret desired configuration and observed tunnel state."""
from uuid import UUID
from shared.model_sources import ModelSourceStore, ModelSourceError

CLOUDFLARE_ENDPOINT = 'https://api.cloudflare.com'

class ChatClientStore(ModelSourceStore):
    def clients(self):
        return self.query('''SELECT c.*, COALESCE(e.revision,0) AS credential_revision,
            COALESCE(e.updating,false) AS credential_updating,
            (heartbeat IS NOT NULL AND heartbeat > now()-interval '30 seconds') AS manager_current,
            (runtime_revision= c.revision AND runtime_heartbeat > now()-interval '45 seconds') AS runtime_ready,
            (SELECT s.status FROM ai.chat_setup s WHERE s.client_id=c.id AND s.revision=c.revision) AS setup_status
            FROM ai.chat_clients c LEFT JOIN ai.credential_cache_epochs e
            ON e.credential_id=c.credential_id AND e.endpoint=c.credential_endpoint ORDER BY lower(name)''')

    def get(self, client_id):
        return next((c for c in self.clients() if str(c['id']) == str(UUID(str(client_id)))), None)

    @staticmethod
    def validate(data):
        data = dict(data)
        data['id'] = str(UUID(str(data['id'])))
        data['credential_id'] = str(UUID(str(data['credential_id'])))
        data['name'] = data['name'].strip()
        data['tunnel_id'] = data['tunnel_id'].strip()
        provider = data.setdefault('provider', 'openai')
        if provider not in {'openai', 'claude'}:
            raise ModelSourceError('Choose OpenAI or Claude.')
        data.setdefault('public_origin', '')
        from shared.chat_providers import public_origin
        try:
            data['tunnel_id'] = str(UUID(data['tunnel_id']))
            data['public_origin'] = public_origin(data['public_origin']) if data['public_origin'] else ''
        except ValueError:
            raise ModelSourceError('Enter a Cloudflare tunnel UUID and public HTTPS origin.') from None
        if data['credential_endpoint'] != CLOUDFLARE_ENDPOINT or not 1 <= len(data['name']) <= 120:
            raise ModelSourceError('This connection requires a Cloudflare credential and a name of 1 to 120 characters.')
        return data

    def save_client(self, data):
        data = self.validate(data)
        self.query('''INSERT INTO ai.chat_clients(id,name,tunnel_id,credential_id,credential_endpoint,enabled,provider,public_origin)
            VALUES(%(id)s,%(name)s,%(tunnel_id)s,%(credential_id)s,%(credential_endpoint)s,%(enabled)s,%(provider)s,%(public_origin)s)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name,tunnel_id=excluded.tunnel_id,
            credential_id=excluded.credential_id,credential_endpoint=excluded.credential_endpoint,
            enabled=excluded.enabled,provider=excluded.provider,public_origin=excluded.public_origin,revision=chat_clients.revision+1,heartbeat=NULL,
            state='pending',message='',test_result='',chatgpt_verified_at=NULL''', data, fetch=False)

    def finalize(self, client_id, origin):
        from shared.chat_providers import public_origin
        origin = public_origin(origin.strip())
        self.query('''UPDATE ai.chat_clients SET public_origin=%s, revision=revision+1,
            runtime_revision=NULL, runtime_message='', chatgpt_verified_at=NULL
            WHERE id=%s AND credential_endpoint=%s ''', (origin, str(UUID(client_id)), CLOUDFLARE_ENDPOINT), fetch=False)

    def action(self, client_id, action):
        updates = {
            'reconnect': "revision=revision+1,heartbeat=NULL,state='pending'",
            'test': "test_requested=test_requested+1,test_result='Queued'",
            'disable': "enabled=false,revision=revision+1,heartbeat=NULL,state='pending'",
            'enable': "enabled=true,revision=revision+1,heartbeat=NULL,state='pending'",
            'verified': "chatgpt_verified_at=now()",
        }
        if action == 'delete':
            self.query('DELETE FROM ai.chat_clients WHERE id=%s', (str(UUID(client_id)),), fetch=False)
        elif action in updates:
            self.query('UPDATE ai.chat_clients SET '+updates[action]+' WHERE id=%s', (str(UUID(client_id)),), fetch=False)
        else:
            raise ModelSourceError('Unknown chat client action.')

    def report(self, row, state, message='', test_result=None):
        self.query('''UPDATE ai.chat_clients SET state=%s,message=%s,heartbeat=now(),
            test_completed=CASE WHEN %s::text IS NULL THEN test_completed ELSE %s END,
            test_result=COALESCE(%s,test_result) WHERE id=%s AND revision=%s''',
            (state,message,test_result,row['test_requested'],test_result,row['id'],row['revision']), fetch=False)
