# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Opt-in real PostgreSQL and HTTP/MCP contract test; isolated database only."""
import pytest
import asyncio
import os
import socket
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock
from uuid import uuid4
import psycopg
import httpx
from psycopg.conninfo import conninfo_to_dict
import uvicorn
from shared.embedding_space import embedding_space


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get('PIPELINE_TEST_DATABASE_URL'), 'isolated PostgreSQL required')
class SearchPostgresTests(unittest.TestCase):
    def setUp(self):
        resolver = patch('app.services.index_version_service.validate_profile', side_effect=lambda p:p)
        resolver.start()
        self.addCleanup(resolver.stop)

    def test_real_mcp_http_search_and_permission_filtering(self):
        """
        GIVEN the search PostgreSQL fixtures used by this case.
        WHEN http.post() runs.
        THEN conninfo_to_dict(url)['dbname'].startswith() is truthy and [t.name for t in
          listing.tools] equals the expected value.
        """
        from app.main import app
        import app.services.search_service as service
        from app.services.persistence_service import PersistenceService
        from types import SimpleNamespace
        from mcp_service.config import Settings
        from mcp_service.server import create_server
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        url=os.environ['PIPELINE_TEST_DATABASE_URL']
        assert conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_')
        folder,other=uuid4(),uuid4()
        profile={'route_type':'local_fastembed','model_reference':'test','vector_dimensions':3}
        with psycopg.connect(url) as c:
            c.execute('CREATE EXTENSION IF NOT EXISTS vector; DROP SCHEMA IF EXISTS indexing CASCADE; DROP SCHEMA IF EXISTS crawl CASCADE')
            c.execute('CREATE SCHEMA crawl; CREATE TABLE crawl.folders(id uuid PRIMARY KEY, is_active boolean DEFAULT true)')
            from tests.index_version_fixtures import install_ai_schema
            install_ai_schema(c)
            for migration in sorted(Path('deployment/sql/migrations/indexing').glob('*.sql')):
                c.execute(migration.read_text().split('-- migrate:down')[0])
            c.execute('INSERT INTO crawl.folders(id) VALUES(%s),(%s)',(folder,other))
        # Exercise the actual indexing persistence path, including the model marker.
        with patch('app.services.persistence_service.settings',SimpleNamespace(database_url=url)):
            persistence=PersistenceService()
            for owner,text,vector in [(folder,'Refunds take five days.',[1,0,0]),(folder,'Shipping takes two days.',[0,1,0]),(other,'PRIVATE other folder',[1,0,0])]:
                generation=uuid4();path='/data/rokorag/sources/native/'+str(owner)+'/'+str(uuid4())+'.txt'
                persistence.begin_embedding_generation(path,generation,1,owner)
                persistence.persist_generation_chunk(path,generation,0,text,vector,embedding_space(profile))
                persistence.finish_generation({'event':{'file_path':path},'generation_id':str(generation),'chunk_count':1,'profile':profile})
        servers=[];threads=[];sockets=[]
        def start(application):
            sock=socket.socket();sock.bind(('127.0.0.1',0));sockets.append(sock)
            port=sock.getsockname()[1]
            server=uvicorn.Server(uvicorn.Config(application,log_level='error'));servers.append(server)
            thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True);threads.append(thread);thread.start()
            for _ in range(100):
                if server.started:return port
                time.sleep(.05)
            raise AssertionError('Test server did not start')
        async def invoke(port):
            async with streamablehttp_client(f'http://127.0.0.1:{port}/mcp', headers={'Authorization':'Bearer test-token'}) as (read,write,_):
                async with ClientSession(read,write) as session:
                    await session.initialize()
                    listing=await session.list_tools()
                    self.assertEqual([t.name for t in listing.tools],['search', 'list_documents', 'get_document', 'get_source_document', 'list_collections'])
                    response=await session.call_tool('search',{'query':'refunds','limit':10,'extensions':['.TXT']})
                    self.assertFalse(response.isError)
                    result=response.structuredContent
                    self.assertEqual(result['results'][0]['text'],'Refunds take five days.')
                    self.assertEqual(len(result['results']),2)
                    self.assertEqual(result['returned_excerpts'], 2)
                    self.assertEqual(result['returned_documents'], 2)
                    self.assertGreater(result['text_tokens'], 0)
                    self.assertEqual(result['token_encoding'], 'cl100k_base')
                    self.assertEqual(result['max_excerpts_per_document'], 2)
                    self.assertFalse(result['results'][0]['shortened'])
                    self.assertNotIn('PRIVATE',str(result))
                    authorization.authorize.assert_called()
                    excluded = await session.call_tool('search', {'query': 'refunds', 'extensions': ['jpg', 'jpeg']})
                    self.assertFalse(excluded.isError)
                    self.assertEqual(excluded.structuredContent['results'], [])
                    # An empty search is a successful result, never a dependency error.
                    with psycopg.connect(url) as connection:
                        connection.execute("UPDATE indexing.documents SET status='partial' WHERE folder_id=%s", (folder,))
                    empty = await session.call_tool('search', {'query': 'refunds'})
                    self.assertFalse(empty.isError)
                    self.assertEqual(len(empty.structuredContent['results']), 2)  # A failed update retains published content.
                    with patch.object(service, 'query_vector', side_effect=TimeoutError('private diagnostic')):
                        async with httpx.AsyncClient() as http:
                            unavailable = await http.post(f'http://127.0.0.1:{port}/mcp',
                                headers={'Authorization': 'Bearer test-token', 'Accept': 'application/json, text/event-stream'},
                                json={'jsonrpc': '2.0', 'id': 99, 'method': 'tools/call',
                                      'params': {'name': 'search', 'arguments': {'query': 'refunds'}}})
                    self.assertEqual(unavailable.status_code, 503)
                    self.assertNotIn('private diagnostic', unavailable.text)
        from mcp.server.auth.provider import AccessToken
        authorization = MagicMock()
        authorization.authorize.side_effect = lambda token, files: [f['sourceId'] == str(folder) for f in files]
        verified = AccessToken(token='test-token', client_id='test', scopes=['rokorag.search'], resource='https://auth.example.test/mcp')
        with patch('mcp_service.setup_activity.SetupActivity.report', new=AsyncMock(return_value={'attempts': []})), patch.dict(os.environ,{'MCP_AUTH_MODE':'native_single_user'}), patch('app.services.chat_authorization.ChatAuthorization', return_value=authorization), patch('mcp_service.auth.NativeTokenVerifier.verify_token', new=AsyncMock(return_value=verified)), patch.object(service,'settings',replace(service.settings,database_url=url)), patch.object(service,'_resolve_embedding_profile',return_value=profile), patch.object(service,'query_vector',return_value=[1,0,0]):
            try:
                backend=start(app)
                mcp=create_server(Settings(f'http://127.0.0.1:{backend}',issuer='https://auth.example.test'))
                port=start(mcp.streamable_http_app())
                asyncio.run(invoke(port))
            finally:
                for server in servers:server.should_exit=True
                for thread in threads:thread.join(timeout=5)
                for sock in sockets:sock.close()
