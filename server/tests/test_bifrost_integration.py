# SPDX-License-Identifier: GPL-3.0-only
"""Run inside the model gateway container with BIFROST_INTEGRATION=1.

Uses its real supervised Bifrost process and loopback mock providers; no real keys.
"""
import json
import os
from pathlib import Path
import threading
import ssl
import subprocess
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch
from uuid import uuid4
import httpx
from bifrost_adapter.runtime import Gateway, create_app, provider_config
from shared.model_sources import ModelSource


@unittest.skipUnless(os.environ.get('BIFROST_INTEGRATION'), 'Run inside the Bifrost container')
class RealGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.seen = []
        seen = self.seen
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                seen.append((self.path, dict(self.headers), body))
                if 'fail' in str(body):
                    self.send_response(429)
                    self.send_header('Retry-After', '7')
                    self.end_headers()
                    self.wfile.write(b'{"error":{"message":"rejected fixture-secret"}}')
                    return
                if body.get('stream'):
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.end_headers()
                    chunk = {'id': 'chat', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'mock', 'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'id': 'call_1', 'type': 'function', 'function': {'name': 'search', 'arguments': '{"q":"test"}'}}]}, 'finish_reason': None}]}
                    self.wfile.write(('data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n').encode())
                    return
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                if self.path.endswith('/converse'):
                    result = {'output': {'message': {'role': 'assistant', 'content': [{'text': 'ok'}]}},
                              'stopReason': 'end_turn', 'usage': {'inputTokens': 1, 'outputTokens': 1, 'totalTokens': 2}}
                elif self.path.endswith('/invoke'):
                    result = {'embeddings': [[0.1, 0.2]], 'response_type': 'embeddings_floats'}
                elif self.path.endswith('/v2/embed'):
                    result = {'id': 'embed', 'embeddings': {'float': [[0.1, 0.2]]},
                              'texts': ['hello'], 'meta': {'billed_units': {'input_tokens': 1}}}
                elif self.path.endswith('/embeddings'):
                    result = {'data': [{'object': 'embedding', 'index': 0, 'embedding': [0.1, 0.2]}], 'model': 'mock', 'usage': {'prompt_tokens': 1, 'total_tokens': 1}}
                elif self.path.endswith('/messages'):
                    result = {'id': 'msg', 'type': 'message', 'role': 'assistant', 'model': 'mock', 'content': [{'type': 'text', 'text': 'ok'}], 'stop_reason': 'end_turn', 'usage': {'input_tokens': 1, 'output_tokens': 1}}
                else:
                    result = {'id': 'chat', 'object': 'chat.completion', 'created': 1, 'model': 'mock', 'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'ok'}, 'finish_reason': 'stop'}]}
                self.wfile.write(json.dumps(result).encode())
            def log_message(self, *args):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.source = ModelSource(str(uuid4()), 'openai', f'http://127.0.0.1:{self.server.server_port}/v1', credential_id=str(uuid4()))
        self.row = dict(id=str(uuid4()), source_id=self.source.id, model_name='mock', provider_model_name='mock', is_active=True, sync_state='applied')
        store = Mock()
        store.deployment.return_value = self.row
        store.source.return_value = self.source
        credentials = Mock()
        credentials.resolve.return_value = 'fixture-secret'
        config = json.loads(next(Path('/tmp').glob('rokorag-bifrost-*/config.json')).read_text())
        self.gateway = Gateway(store, credentials, setup_token=config['setup_token'], catalog={})
        self.client = httpx.AsyncClient(base_url='http://adapter', transport=httpx.ASGITransport(app=create_app(self.gateway, 'fixture-master')),
            headers={'Authorization': 'Bearer fixture-master'})

    async def asyncTearDown(self):
        self.gateway.cache.close()
        await self.client.aclose()
        await self.gateway.client.aclose()
        self.server.shutdown()
        self.server.server_close()
        for path in next(Path('/tmp').glob('rokorag-bifrost-*')).rglob('*'):
            if path.is_file():
                self.assertNotIn(b'fixture-secret', path.read_bytes(), str(path))
                self.assertNotIn(b'replacement-fixture-key', path.read_bytes(), str(path))

    async def test_openai_embedding_and_local_prefix(self):
        """
        GIVEN the bifrost integration fixtures used by this case.
        WHEN the client sends POST /embeddings.
        THEN result.status_code equals 200 and result.json()['data'][0]['embedding']
          equals [0.1, 0.2].
        """
        result = await self.client.post('/embeddings', json={'model': self.row['id'], 'input': ['hello']})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['data'][0]['embedding'], [0.1, 0.2])
        self.assertEqual(self.seen[-1][0], '/v1/embeddings')
        self.assertEqual({k.lower(): v for k, v in self.seen[-1][1].items()}['authorization'], 'Bearer fixture-secret')
        self.source.provider = 'local'
        self.source.endpoint = self.source.endpoint.replace('/v1', '/custom/v1')
        result = await self.client.post('/chat/completions', json={'model': self.row['id'], 'messages': [{'role': 'user', 'content': 'hello'}]})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.seen[-1][0], '/custom/v1/chat/completions')

    async def test_anthropic_and_redacted_rate_limit(self):
        """
        GIVEN the bifrost integration fixtures used by this case.
        WHEN the client sends POST /chat/completions.
        THEN result.status_code equals 200 and self.seen[-1][0] equals '/v1/messages'.
        """
        self.source.provider = 'anthropic'
        result = await self.client.post('/chat/completions', json={'model': self.row['id'], 'messages': [{'role': 'user', 'content': 'hello'}], 'max_tokens': 10})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.seen[-1][0], '/v1/messages')
        self.assertEqual({k.lower(): v for k, v in self.seen[-1][1].items()}['x-api-key'], 'fixture-secret')
        result = await self.client.post('/chat/completions', json={'model': self.row['id'], 'messages': [{'role': 'user', 'content': 'fail'}], 'max_tokens': 10})
        self.assertEqual(result.status_code, 429, result.text)
        self.assertNotIn('fixture-secret', result.text)
        self.assertEqual(result.headers['Retry-After'], '7')

    async def test_streaming_tools_and_key_replacement(self):
        """
        GIVEN the bifrost integration fixtures used by this case.
        WHEN the client sends POST /chat/completions.
        THEN result.status_code equals 200 and 'tool_calls' appears in result.text.
        """
        result = await self.client.post('/chat/completions', json={'model': self.row['id'], 'stream': True, 'messages': [{'role': 'user', 'content': 'hello'}]})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn('tool_calls', result.text)
        self.assertIn('[DONE]', result.text)
        self.gateway.credentials.resolve.return_value = 'replacement-fixture-key'
        result = await self.client.post('/embeddings', json={'model': self.row['id'], 'input': ['hello']})
        self.assertEqual(result.status_code, 200)
        self.assertEqual({k.lower(): v for k, v in self.seen[-1][1].items()}['authorization'], 'Bearer replacement-fixture-key')

    async def test_cohere_native_embedding_conversion(self):
        """
        GIVEN the bifrost integration fixtures used by this case.
        WHEN the client sends POST /embeddings.
        THEN result.status_code equals 200 and result.json()['data'][0]['embedding']
          equals [0.1, 0.2].
        """
        self.source.provider = 'cohere'
        self.source.endpoint = self.source.endpoint.removesuffix('/v1')
        for purpose in ('document', 'query'):
            result = await self.client.post('/embeddings', json={'model': self.row['id'], 'input': ['hello'],
                'metadata': {'rokorag_embedding_input_type': purpose}})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()['data'][0]['embedding'], [0.1, 0.2])
            path, headers, body = self.seen[-1]
            self.assertEqual(path, '/v2/embed')
            self.assertEqual(body['texts'], ['hello'])
            self.assertEqual(body['input_type'], 'search_' + purpose)
            self.assertEqual(body['truncate'], 'NONE')
            self.assertEqual({k.lower(): v for k, v in headers.items()}['authorization'], 'Bearer fixture-secret')

    async def test_groq_native_chat(self):
        """
        GIVEN the bifrost integration fixtures used by this case.
        WHEN the client sends POST /chat/completions.
        THEN result.status_code equals 200 and self.seen[-1][0] equals
          '/openai/v1/chat/completions'.
        """
        self.source.provider = 'groq'
        self.source.endpoint = self.source.endpoint.removesuffix('/v1') + '/openai'
        result = await self.client.post('/chat/completions', json={'model': self.row['id'],
            'messages': [{'role': 'user', 'content': 'hello'}]})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.seen[-1][0], '/openai/v1/chat/completions')

    async def test_bedrock_api_key_region_chat_and_cohere_embeddings(self):
        # Start the container with --network none and
        # --add-host bedrock-runtime.eu-west-1.amazonaws.com:127.0.0.1.
        # TLS validates against a test CA; no real AWS service or key is used.
        """
        GIVEN the bifrost integration fixtures used by this case.
        WHEN the client sends POST /embeddings.
        THEN response.status_code equals 200 and len() equals 2.
        """
        with tempfile.TemporaryDirectory() as directory:
            cert, key = Path(directory) / 'cert.pem', Path(directory) / 'key.pem'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                '-keyout', str(key), '-out', str(cert), '-days', '1',
                '-subj', '/CN=bedrock-runtime.eu-west-1.amazonaws.com',
                '-addext', 'subjectAltName=DNS:bedrock-runtime.eu-west-1.amazonaws.com'],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server = ThreadingHTTPServer(('127.0.0.1', 443), self.server.RequestHandlerClass)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.source.provider = 'bedrock'
            self.source.endpoint = 'https://bedrock-runtime.eu-west-1.amazonaws.com'
            def trusted_config(source):
                name, config = provider_config(source)
                config['network_config']['ca_cert_pem'] = cert.read_text()
                return name, config
            try:
                with patch('bifrost_adapter.runtime.provider_config', side_effect=trusted_config):
                    self.row['provider_model_name'] = 'cohere.embed-v4:0'
                    for purpose in ('document', 'query'):
                        response = await self.client.post('/embeddings', json={'model': self.row['id'],
                            'input': ['hello'], 'metadata': {'rokorag_embedding_input_type': purpose}})
                        self.assertEqual(response.status_code, 200, response.text)
                        vector = response.json()['data'][0]['embedding']
                        self.assertEqual(len(vector), 2)
                        for actual, expected in zip(vector, [0.1, 0.2]):
                            self.assertAlmostEqual(actual, expected)
                        path, headers, body = self.seen[-1]
                        self.assertEqual(path, '/model/cohere.embed-v4:0/invoke')
                        self.assertEqual(body['texts'], ['hello'])
                        self.assertEqual(body['input_type'], 'search_' + purpose)
                        self.assertEqual({k.lower(): v for k, v in headers.items()}['authorization'], 'Bearer fixture-secret')
                    self.row['provider_model_name'] = 'eu.cohere.embed-v4:0'
                    self.gateway.credentials.resolve.return_value = 'replacement-fixture-key'
                    response = await self.client.post('/embeddings', json={'model': self.row['id'], 'input': ['hello']})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(self.seen[-1][0], '/model/eu.cohere.embed-v4:0/invoke')
                    self.assertEqual({k.lower(): v for k, v in self.seen[-1][1].items()}['authorization'], 'Bearer replacement-fixture-key')
                    self.row['provider_model_name'] = 'cohere.command-r-v1:0'
                    response = await self.client.post('/chat/completions', json={'model': self.row['id'],
                        'messages': [{'role': 'user', 'content': 'hello'}], 'max_tokens': 10})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()['choices'][0]['message']['content'], 'ok')
                    self.assertEqual(self.seen[-1][0], '/model/cohere.command-r-v1:0/converse')
            finally:
                server.shutdown()
                server.server_close()

if __name__ == '__main__':
    unittest.main()
