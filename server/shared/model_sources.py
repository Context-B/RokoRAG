# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Authoritative non-secret source and deployment registry."""
from __future__ import annotations

import os
import json
from contextlib import contextmanager
from dataclasses import dataclass, asdict
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from shared.model_providers import PROVIDERS, provider_label, bedrock_region, validate_bedrock_model


class ModelSourceError(RuntimeError):
    pass


def normalize_endpoint(value: str) -> str:
    value = value.strip().rstrip('/')
    parsed = urlsplit(value)
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment
            or any(c.isspace() or ord(c) < 32 for c in value)):
        raise ModelSourceError('Use an HTTP or HTTPS endpoint without credentials, query, or fragment.')
    try:
        parsed.port
    except ValueError as error:
        raise ModelSourceError('Invalid endpoint port.') from error
    return urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path, '', ''))


@dataclass
class ModelSource:
    id: str
    provider: str
    endpoint: str
    api_version: str = ''
    credential_id: str | None = None
    local_name: str | None = None

    def validate(self):
        self.id = str(UUID(str(self.id)))
        if self.provider not in PROVIDERS:
            raise ModelSourceError('A supported provider is required.')
        definition = PROVIDERS[self.provider]
        if definition.unavailable:
            raise ModelSourceError(definition.unavailable)
        self.local_name = (self.local_name or '').strip() or None
        if self.provider == 'local' and (not self.local_name or len(self.local_name) > 120):
            raise ModelSourceError('Enter a unique local provider name (1–120 characters).')
        if self.provider != 'local' and self.local_name:
            raise ModelSourceError('Only local providers have a custom name.')
        self.endpoint = normalize_endpoint(self.endpoint)
        if self.provider == 'bedrock':
            try:
                bedrock_region(self.endpoint)
            except ValueError as error:
                raise ModelSourceError(str(error)) from None
            if self.api_version:
                raise ModelSourceError('Leave API version blank for AWS Bedrock.')
        if self.credential_id:
            self.credential_id = str(UUID(str(self.credential_id)))
        if not definition.key_optional and not self.credential_id:
            raise ModelSourceError('This provider requires a Native credential.')

    @property
    def label(self):
        provider = provider_label(self.provider)
        return f'{self.local_name or provider} - {self.endpoint}'

    @property
    def bifrost_provider(self):
        """Return the gateway provider name for this stored source."""
        return 'openai' if self.provider == 'local' else self.provider


class ModelSourceStore:
    @contextmanager
    def credential_update(self, credential_id, endpoint):
        """Invalidate before Native writes; uncertain writes remain blocked until retried."""
        try:
            with psycopg.connect(self.database_url, autocommit=True) as connection:
                # Serialize updates of the same Native binding across Console replicas.
                connection.execute('SELECT pg_advisory_lock(hashtextextended(%s, 0))',
                                   (json.dumps([str(credential_id), endpoint]),))
                connection.execute('''INSERT INTO ai.credential_cache_epochs(credential_id,endpoint,updating)
                    VALUES (%s,%s,true) ON CONFLICT(credential_id,endpoint) DO UPDATE
                    SET revision=credential_cache_epochs.revision+1, updating=true''', (credential_id, endpoint))
                yield
                connection.execute('''UPDATE ai.credential_cache_epochs SET revision=revision+1, updating=false
                    WHERE credential_id=%s AND endpoint=%s''', (credential_id, endpoint))
        except psycopg.Error:
            raise ModelSourceError('Unable to invalidate provider credentials. Retry the key replacement before using this connection.') from None

    def credential_cache_states(self, keys):
        """Return current epochs only for live runs and usable provider bindings."""
        if not keys:
            return {}
        rows = self.query('''WITH requested AS (
            SELECT * FROM jsonb_to_recordset(%s::jsonb)
            AS r(job_id uuid, run_number integer, credential_id uuid, endpoint text))
            SELECT r.*, COALESCE(e.revision,0) AS revision FROM requested r
            JOIN indexing.bulk_index_jobs j ON j.id=r.job_id AND j.run_number=r.run_number
            LEFT JOIN ai.credential_cache_epochs e USING(credential_id,endpoint)
            WHERE j.status IN ('queued','preparing','running') AND NOT j.provider_paused
            AND NOT COALESCE(e.updating,false)
            AND EXISTS (SELECT 1 FROM ai.model_sources s WHERE s.credential_id=r.credential_id AND s.endpoint=r.endpoint)''',
            (json.dumps([dict(zip(('job_id','run_number','credential_id','endpoint'), key)) for key in keys]),))
        return {(str(r['job_id']), r['run_number'], str(r['credential_id']), r['endpoint']): r['revision'] for r in rows}

    def __init__(self, database_url: str | None = None):
        self.database_url = database_url or os.environ.get('ROKORAG_DATABASE_URL') or os.environ['DATABASE_URL']

    def query(self, sql, args=(), *, fetch=True):
        try:
            with psycopg.connect(self.database_url, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(sql, args)
                    return cursor.fetchall() if fetch else None
        except psycopg.Error as error:
            if getattr(error.diag, 'constraint_name', None) == 'model_sources_local_name_key':
                raise ModelSourceError('A local provider with this name already exists. Choose a unique name.') from None
            if getattr(error.diag, 'constraint_name', None) in {'chat_clients_provider_singleton', 'chat_clients_claude_singleton'}:
                raise ModelSourceError('This chat type is already configured. Manage the existing connection instead.') from None
            raise ModelSourceError('Unable to apply AI configuration. Check references, unique names, and database availability.') from error

    def list_sources(self):
        return [ModelSource(**row) for row in self.query('SELECT * FROM ai.model_sources ORDER BY provider, endpoint, id')]

    def source(self, source_id):
        rows = self.query('SELECT * FROM ai.model_sources WHERE id=%s', (str(UUID(str(source_id))),))
        if not rows:
            raise ModelSourceError('Model source does not exist.')
        return ModelSource(**rows[0])

    def save(self, source: ModelSource):
        source.validate()
        self.query('''INSERT INTO ai.model_sources(id,provider,endpoint,api_version,credential_id,local_name)
            VALUES (%(id)s,%(provider)s,%(endpoint)s,%(api_version)s,%(credential_id)s,%(local_name)s)
            ON CONFLICT(id) DO UPDATE SET endpoint=excluded.endpoint,
                api_version=excluded.api_version, credential_id=excluded.credential_id, local_name=excluded.local_name
            WHERE model_sources.provider=excluded.provider RETURNING id''', asdict(source)) or self._provider_error()
        return source

    @staticmethod
    def _provider_error():
        raise ModelSourceError('Create a new source to change provider type.')

    def delete(self, source_id):
        source_id = str(UUID(str(source_id)))
        try:
            with psycopg.connect(self.database_url) as connection:
                if not connection.execute('SELECT id FROM ai.model_sources WHERE id=%s FOR UPDATE', (source_id,)).fetchone():
                    raise ModelSourceError('This provider no longer exists. Reload the list.')
                count = connection.execute('SELECT count(*) FROM ai.model_deployments WHERE source_id=%s', (source_id,)).fetchone()[0]
                if count:
                    raise ModelSourceError(f'This provider is in use by {count} model(s). Remove or reassign those models first.')
                connection.execute('DELETE FROM ai.model_sources WHERE id=%s', (source_id,))
        except psycopg.Error as error:
            raise ModelSourceError('Unable to remove this provider. Reload and try again.') from error

    def usage_counts(self):
        return {str(row['source_id']): row['count'] for row in self.query(
            'SELECT source_id,count(*) AS count FROM ai.model_deployments GROUP BY source_id')}

    def deployments(self):
        return self.query('SELECT * FROM ai.model_deployments ORDER BY model_name')

    def deployment(self, model_id):
        rows = self.query('SELECT * FROM ai.model_deployments WHERE id=%s', (str(UUID(str(model_id))),))
        if not rows:
            raise ModelSourceError('Model deployment does not exist.')
        return rows[0]

    def save_deployment(self, model_id, model):
        source = self.source(model.source_id)
        if source.provider == 'bedrock':
            try:
                validate_bedrock_model(model.provider_model_name.strip())
            except ValueError as error:
                raise ModelSourceError(str(error)) from None
        self.query('''INSERT INTO ai.model_deployments(id,source_id,model_name,provider_model_name,is_active)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET
            source_id=excluded.source_id, model_name=excluded.model_name, provider_model_name=excluded.provider_model_name,
            is_active=excluded.is_active, sync_state='pending', revision=model_deployments.revision+1 ''',
            (model_id, model.source_id, model.model_name.strip(), model.provider_model_name.strip(), model.is_active), fetch=False)

    def mark(self, model_id, state, revision):
        rows = self.query('UPDATE ai.model_deployments SET sync_state=%s WHERE id=%s AND revision=%s RETURNING id',
                          (state, model_id, revision))
        if not rows:
            self.query("UPDATE ai.model_deployments SET sync_state='pending' WHERE id=%s", (model_id,), fetch=False)
            raise ModelSourceError('A newer model edit is pending. Retry application of the current configuration.')
