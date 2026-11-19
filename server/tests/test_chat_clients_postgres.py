# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Opt-in tests against a disposable PostgreSQL database."""
import pytest
import os
from pathlib import Path
import unittest
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import psycopg
from psycopg.conninfo import conninfo_to_dict
from shared.chat_clients import ChatClientStore
from shared.model_sources import ModelSourceError


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get('PIPELINE_TEST_DATABASE_URL'), 'isolated PostgreSQL required')
class ChatClientPostgresTests(unittest.TestCase):
    def test_cloudflare_migration_removes_only_legacy_chatgpt_and_setup(self):
        """
        GIVEN the chat clients PostgreSQL case configured with URL.
        WHEN conninfo_to_dict(url)['dbname'].startswith() runs.
        THEN cloudflare migration removes only legacy ChatGPT and setup.
        """
        url = os.environ['PIPELINE_TEST_DATABASE_URL']
        self.assertTrue(conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_'))
        migrations = Path('deployment/sql/migrations/ai')
        with psycopg.connect(url) as connection:
            connection.execute('DROP SCHEMA IF EXISTS ai CASCADE; CREATE SCHEMA ai')
            for name in ('004_credential_cache_epochs.sql', '007_chat_clients.sql',
                         '010_claude_chat_clients.sql', '011_chat_client_singletons.sql',
                         '012_claude_tunnel_setup.sql', '018_chat_setup.sql',
                         '020_chatgpt_cloudflare.sql'):
                connection.execute((migrations / name).read_text().split('-- migrate:down')[0])
            legacy, claude, credential = uuid4(), uuid4(), uuid4()
            connection.execute('INSERT INTO ai.chat_clients (id,name,tunnel_id,credential_id,credential_endpoint) '
                               'VALUES (%s,%s,%s,%s,%s)',
                               (legacy, 'Legacy ChatGPT', 'tunnel_old', credential, 'https://api.openai.com'))
            connection.execute('INSERT INTO ai.chat_clients '
                               '(id,name,tunnel_id,credential_id,credential_endpoint,provider) '
                               'VALUES (%s,%s,%s,%s,%s,%s)',
                               (claude, 'Claude', str(uuid4()), uuid4(), 'https://api.cloudflare.com', 'claude'))
            connection.execute('INSERT INTO ai.chat_setup '
                               '(client_id,revision,attempt,challenge) VALUES (%s,1,%s,%s)',
                               (legacy, uuid4(), uuid4()))
            connection.execute('INSERT INTO ai.credential_cache_epochs (credential_id,endpoint) '
                               'VALUES (%s,%s)', (credential, 'https://api.openai.com'))
            connection.execute((migrations / '021_cloudflare_only_chatgpt.sql').read_text().split('-- migrate:down')[0])
            self.assertEqual(connection.execute('SELECT id FROM ai.chat_clients').fetchall(), [(claude,)])
            self.assertEqual(connection.execute('SELECT count(*) FROM ai.chat_setup').fetchone()[0], 0)
            self.assertEqual(connection.execute('SELECT count(*) FROM ai.credential_cache_epochs').fetchone()[0], 1)
            with self.assertRaises(psycopg.errors.CheckViolation):
                with connection.transaction():
                    connection.execute('INSERT INTO ai.chat_clients '
                                       '(id,name,tunnel_id,credential_id,credential_endpoint) '
                                       'VALUES (%s,%s,%s,%s,%s)',
                                       (uuid4(), 'Old again', 'tunnel_old', credential, 'https://api.openai.com'))
            connection.execute('INSERT INTO ai.chat_clients '
                               '(id,name,tunnel_id,credential_id,credential_endpoint) '
                               'VALUES (%s,%s,%s,%s,%s)',
                               (uuid4(), 'ChatGPT Cloudflare', str(uuid4()), uuid4(), 'https://api.cloudflare.com'))

    def test_pending_migration_preserves_finalized_origins_and_refuses_unsafe_rollback(self):
        """
        GIVEN the chat clients PostgreSQL case configured with URL.
        WHEN conninfo_to_dict(url)['dbname'].startswith() runs.
        THEN pending migration preserves finalized origins and refuses unsafe rollback.
        """
        url = os.environ['PIPELINE_TEST_DATABASE_URL']
        self.assertTrue(conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_'))
        migrations = Path('deployment/sql/migrations/ai')
        with psycopg.connect(url) as connection:
            connection.execute('DROP SCHEMA IF EXISTS ai CASCADE; CREATE SCHEMA ai')
            for name in ('004_credential_cache_epochs.sql', '007_chat_clients.sql',
                         '010_claude_chat_clients.sql', '011_chat_client_singletons.sql', '018_chat_setup.sql'):
                connection.execute((migrations / name).read_text().split('-- migrate:down')[0])
        store = ChatClientStore(url)
        row = dict(id=str(uuid4()), name='Existing Claude', tunnel_id=str(uuid4()), credential_id=str(uuid4()),
                   credential_endpoint='https://api.cloudflare.com', enabled=True, provider='claude',
                   public_origin='https://existing.example.test')
        store.save_client(row)
        up, down = (migrations / '012_claude_tunnel_setup.sql').read_text().split('-- migrate:down')
        with psycopg.connect(url) as connection:
            connection.execute(up)
        saved = store.get(row['id'])
        self.assertEqual(saved['public_origin'], row['public_origin'])
        self.assertEqual(str(saved['credential_id']), row['credential_id'])
        self.assertFalse(saved['runtime_ready'])
        store.save_client(dict(row, public_origin=''))
        with self.assertRaises(psycopg.errors.CheckViolation):
            with psycopg.connect(url) as connection:
                connection.execute(down)
        self.assertEqual(store.get(row['id'])['public_origin'], '')
        store.finalize(row['id'], row['public_origin'])
        with psycopg.connect(url) as connection:
            connection.execute(down)
            connection.execute(up)  # a clean rollback also supports upgrading again
        self.assertEqual(store.get(row['id'])['public_origin'], row['public_origin'])

    def test_configuration_and_runtime_state(self):
        """
        GIVEN the chat clients PostgreSQL case configured with URL.
        WHEN conninfo_to_dict(url)['dbname'].startswith() runs.
        THEN conninfo_to_dict(url)['dbname'].startswith() is true and
          store.clients()[0]['manager_current'] is true.
        """
        url=os.environ['PIPELINE_TEST_DATABASE_URL']
        self.assertTrue(conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_'))
        with psycopg.connect(url) as connection:
            connection.execute('DROP SCHEMA IF EXISTS ai CASCADE; CREATE SCHEMA ai')
            for name in ('004_credential_cache_epochs.sql','007_chat_clients.sql','010_claude_chat_clients.sql','011_chat_client_singletons.sql','012_claude_tunnel_setup.sql','018_chat_setup.sql','020_chatgpt_cloudflare.sql','021_cloudflare_only_chatgpt.sql'):
                connection.execute((Path('deployment/sql/migrations/ai')/name).read_text().split('-- migrate:down')[0])
        store=ChatClientStore(url)
        data=dict(id=str(uuid4()),name='Personal',tunnel_id=str(uuid4()),credential_id=str(uuid4()),
                  credential_endpoint='https://api.cloudflare.com',enabled=True)
        store.save_client(data)
        with self.assertRaisesRegex(ModelSourceError, 'already configured'):
            store.save_client(dict(data, id=str(uuid4()), name='Other', tunnel_id=str(uuid4()), enabled=False))
        original=store.clients()[0]
        store.report(original,'connected')
        self.assertTrue(store.clients()[0]['manager_current'])
        for duplicate in ({'name':'PERSONAL','tunnel_id':str(uuid4())}, {'name':'Other'}):
            with self.assertRaises(ModelSourceError):
                store.save_client(dict(data, id=str(uuid4()), **duplicate))
        with store.credential_update(data['credential_id'],data['credential_endpoint']):
            self.assertTrue(store.clients()[0]['credential_updating'])
        self.assertFalse(store.clients()[0]['credential_updating'])
        self.assertGreater(store.clients()[0]['credential_revision'],original['credential_revision'])
        store.action(data['id'],'verified')
        self.assertIsNotNone(store.clients()[0]['chatgpt_verified_at'])
        store.save_client(dict(data,tunnel_id=str(uuid4())))
        store.report(original,'connected')  # A stale process cannot report readiness for new settings.
        current=store.clients()[0]
        self.assertFalse(current['manager_current'])
        self.assertIsNone(current['chatgpt_verified_at'])
        store.action(data['id'],'test');current=store.clients()[0]
        self.assertGreater(current['test_requested'],current['test_completed'])
        store.report(current,'connected',test_result='Passed')
        self.assertEqual(store.clients()[0]['test_requested'],store.clients()[0]['test_completed'])
        store.action(data['id'],'disable');self.assertFalse(store.clients()[0]['enabled'])
        store.action(data['id'],'delete');self.assertEqual(store.clients(),[])
        claude = dict(data, id=str(uuid4()), name='Claude', provider='claude',
            tunnel_id=str(uuid4()), credential_endpoint='https://api.cloudflare.com',
            public_origin='https://rokorag.example.test')
        store.save_client(claude)
        self.assertEqual(store.clients()[0]['provider'], 'claude')
        self.assertEqual(store.clients()[0]['public_origin'], claude['public_origin'])
        from shared.claude_runtime import resolve, report
        from shared.chat_configuration import chat_configuration
        from tests.test_swarm_deploy import configuration
        defaults = chat_configuration(configuration())
        with psycopg.connect(url) as connection:
            desired, identity = resolve(connection, defaults, True)
            self.assertEqual(desired['claude']['issuer'], claude['public_origin'])
            report(connection, identity, True)
        self.assertTrue(store.get(claude['id'])['runtime_ready'])
        store.finalize(claude['id'], 'https://changed.example.test')
        self.assertFalse(store.get(claude['id'])['runtime_ready'])
        with psycopg.connect(url) as connection:
            report(connection, identity, True)  # stale acknowledgement cannot finalize a newer revision
        self.assertFalse(store.get(claude['id'])['runtime_ready'])
        with self.assertRaises(ModelSourceError):
            store.save_client(dict(claude, id=str(uuid4()), name='Second Claude', tunnel_id=str(uuid4())))
        store.action(claude['id'], 'delete')
        store.save_client(dict(claude, public_origin=''))
        self.assertEqual(store.get(claude['id'])['public_origin'], '')
        with psycopg.connect(url) as connection:
            desired, _ = resolve(connection, defaults, True)
            self.assertEqual(desired['claude']['mode'], 'disabled')
        store.action(claude['id'], 'delete')
        barrier = Barrier(2)
        def save_concurrently(number):
            barrier.wait(timeout=5)
            try:
                store.save_client(dict(data, id=str(uuid4()), name=f'Concurrent {number}', tunnel_id=str(uuid4())))
                return True
            except ModelSourceError:
                return False
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(save_concurrently, (1, 2))), [False, True])
        self.assertEqual(len(store.clients()), 1)

    def test_migration_refuses_duplicates_without_deleting_them(self):
        """
        GIVEN the chat clients PostgreSQL case configured with URL.
        WHEN conninfo_to_dict(url)['dbname'].startswith() runs.
        THEN conninfo_to_dict(url)['dbname'].startswith() is true and the expected value
          equals 2.
        """
        url = os.environ['PIPELINE_TEST_DATABASE_URL']
        self.assertTrue(conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_'))
        migrations = Path('deployment/sql/migrations/ai')
        with psycopg.connect(url) as connection:
            connection.execute('DROP SCHEMA IF EXISTS ai CASCADE; CREATE SCHEMA ai')
            for name in ('004_credential_cache_epochs.sql', '007_chat_clients.sql', '010_claude_chat_clients.sql'):
                connection.execute((migrations / name).read_text().split('-- migrate:down')[0])
        for number in (1, 2):
            with psycopg.connect(url) as connection:
                connection.execute('INSERT INTO ai.chat_clients '
                                   '(id,name,tunnel_id,credential_id,credential_endpoint) '
                                   'VALUES (%s,%s,%s,%s,%s)',
                                   (uuid4(), f'Existing {number}', f'tunnel_{number}', uuid4(),
                                    'https://api.openai.com'))
        with self.assertRaisesRegex(psycopg.Error, 'Keep only one'):
            with psycopg.connect(url) as connection:
                connection.execute((migrations / '011_chat_client_singletons.sql').read_text().split('-- migrate:down')[0])
        with psycopg.connect(url) as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM ai.chat_clients').fetchone()[0], 2)
