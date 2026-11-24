"""Exercise the gateway API with in-memory model data and a simulated upstream."""
# SPDX-License-Identifier: GPL-3.0-only
import json
import unittest
from unittest.mock import Mock
from uuid import uuid4
import httpx
from bifrost_adapter.runtime import Gateway, create_app, provider_config
from shared.model_sources import ModelSource
from shared.provider_credentials import ProviderCredentialError


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.source = ModelSource(str(uuid4()), 'openai', 'https://provider.test/v1', credential_id=str(uuid4()))
        self.row = dict(id=str(uuid4()), source_id=self.source.id, model_name='embedding',
                        provider_model_name='text-embedding-3-small', is_active=True, sync_state='applied')
        self.store = Mock()
        self.store.deployment.return_value = self.row
        self.store.deployments.return_value = [self.row]
        self.store.source.return_value = self.source
        self.credentials = Mock()
        self.credentials.resolve.return_value = 'secret-"-key'
        self.requests = []
        self.status = 200
        self.body = {'data': [{'embedding': [0.1, 0.2]}]}
        self.stream = None
        async def transport(request):
            self.requests.append(request)
            if request.url.path.startswith('/api/providers'):
                return httpx.Response(201, json={})
            if self.stream is not None:
                return httpx.Response(200, content=self.stream, headers={'content-type': 'text/event-stream'})
            return httpx.Response(self.status, json=self.body, headers={'Retry-After': '12'})
        self.upstream = httpx.AsyncClient(base_url='http://127.0.0.1:8080', transport=httpx.MockTransport(transport))
        self.gateway = Gateway(self.store, self.credentials, self.upstream, catalog={})
        self.client = httpx.AsyncClient(base_url='http://adapter', transport=httpx.ASGITransport(app=create_app(self.gateway, 'master')),
                                      headers={'Authorization': 'Bearer master'})

    async def asyncTearDown(self):
        self.gateway.cache.close()
        await self.client.aclose()
        await self.upstream.aclose()

    async def test_model_metadata_supports_both_query_names(self):
        """GIVEN a model deployment and old and new metadata clients.
        WHEN either client requests the model by ID.
        THEN both receive the same model with their expected metadata key.
        """
        url = '/v2/model/info'
        legacy = await self.client.get(url, params={'litellm_model_id': self.row['id']})
        canonical = await self.client.get(url, params={
            'bifrost_model_id': self.row['id'], 'litellm_model_id': 'ignored'})
        self.assertEqual((legacy.status_code, canonical.status_code), (200, 200))
        self.assertEqual(legacy.json(), canonical.json())
        model, = canonical.json()['data']
        self.assertEqual(model['model_info']['id'], self.row['id'])
        self.assertEqual(model['bifrost_params'], model['litellm_params'])
        self.store.deployment.assert_called_with(self.row['id'])

    async def test_health_reports_bifrost_only_when_runtime_is_ready(self):
        """GIVEN an adapter with a loopback runtime.
        WHEN the installer probes liveness before and after runtime readiness.
        THEN it observes a failure followed by a healthy BiFrost status.
        """
        self.status = 503
        pending = await self.client.get('/health/liveliness', headers={'Authorization': ''})
        self.status = 200
        ready = await self.client.get('/health/liveliness', headers={'Authorization': ''})
        self.assertEqual(pending.status_code, 503)
        self.assertEqual(ready.json(), {'status': 'ok', 'gateway': 'bifrost'})

    async def test_registered_model_routes_with_native_key_only_on_inference(self):
        """
        GIVEN bifrost adapter with native key only on inference.
        WHEN the client sends POST /embeddings.
        THEN response.status_code equals 200 and self.credentials.resolve.return_value
          is absent from self.requests[0].content.decode().
        """
        response = await self.client.post('/embeddings', json={'model': self.row['id'], 'input': ['hello']})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.credentials.resolve.return_value, self.requests[0].content.decode())
        forwarded = self.requests[2]
        self.assertEqual(forwarded.headers['authorization'], 'Bearer secret-"-key')
        self.assertEqual(json.loads(forwarded.content)['model'], provider_config(self.source)[0] + '/text-embedding-3-small')
        self.assertEqual(forwarded.headers['x-model-provider'], provider_config(self.source)[0])
        self.assertNotIn('master', str(forwarded.headers))

    async def test_authentication_and_overrides_fail_before_credentials(self):
        """
        GIVEN the bifrost adapter fixtures used by this case.
        WHEN the client sends POST /embeddings.
        THEN response.status_code equals 401 and response.status_code equals 400.
        """
        response = await self.client.post('/embeddings', json={}, headers={'Authorization': 'Bearer wrong'})
        self.assertEqual(response.status_code, 401)
        for field in ('api_key', 'base_url', 'extra_headers', 'provider', 'extra_fields', 'fallbacks'):
            response = await self.client.post('/embeddings', json={'model': self.row['id'], field: 'override'})
            self.assertEqual(response.status_code, 400)
        self.credentials.resolve.assert_not_called()
        self.assertFalse(self.requests)

    async def test_disabled_and_unapplied_models_fail_closed(self):
        """
        GIVEN the bifrost adapter fixtures used by this case.
        WHEN the client sends POST /embeddings.
        THEN response.status_code equals 409 and self.credentials.resolve receives no
          calls.
        """
        for change in ({'is_active': False}, {'is_active': True, 'sync_state': 'failed'}):
            self.row.update(change)
            response = await self.client.post('/embeddings', json={'model': self.row['id']})
            self.assertEqual(response.status_code, 409)
        self.credentials.resolve.assert_not_called()

    async def test_native_failure_has_pause_header(self):
        """
        GIVEN the bifrost adapter fixtures used by this case.
        WHEN the client sends POST /embeddings.
        THEN native failure has pause header.
        """
        self.credentials.resolve.side_effect = ProviderCredentialError('Credential is unavailable.')
        response = await self.client.post('/embeddings', json={'model': self.row['id']})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers['X-ROKORAG-Failure'], 'credential_unavailable')
        self.assertIn('Credential is unavailable', response.text)
        self.assertFalse(self.requests)

    async def test_provider_error_redacts_json_escaped_key_and_preserves_retry(self):
        """
        GIVEN the bifrost adapter fixtures used by this case.
        WHEN the client sends POST /embeddings.
        THEN provider error redacts JSON escaped key and preserves retry.
        """
        self.status = 429
        self.body = {'error': {'message': 'Rejected secret-"-key'}}
        response = await self.client.post('/embeddings', json={'model': self.row['id']})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers['Retry-After'], '12')
        self.assertEqual(response.json()['error']['message'], 'Rejected [redacted]')

    async def test_stream_redacts_key_and_preserves_tool_deltas(self):
        """
        GIVEN the bifrost adapter case configured with event.
        WHEN the client sends POST /chat/completions.
        THEN stream redacts key and preserves tool deltas.
        """
        event = {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '{'}}]}}], 'error': 'secret-"-key'}
        self.stream = ('data: ' + json.dumps(event) + '\n\ndata: [DONE]\n\n').encode()
        response = await self.client.post('/chat/completions', json={'model': self.row['id'], 'stream': True})
        for value in ('tool_calls', '[DONE]', '[redacted]'):
            self.assertIn(value, response.text)
        self.assertNotIn('secret-', response.text)

    async def test_endpoint_change_has_no_stale_destination(self):
        """
        GIVEN the bifrost adapter fixtures used by this case.
        WHEN self.gateway.ensure_provider() runs.
        THEN endpoint change has no stale destination.
        """
        await self.gateway.ensure_provider(self.source)
        self.source.endpoint = 'https://new.test/prefix/v1'
        await self.gateway.ensure_provider(self.source)
        configs = [json.loads(r.content) for r in self.requests if r.url.path == '/api/providers']
        self.assertNotEqual(configs[0]['provider'], configs[1]['provider'])
        self.assertEqual(configs[1]['network_config']['base_url'], self.source.endpoint)
        self.assertNotIn('keys', configs[1])

    async def test_inventory_preserves_ids_and_embedding_dimensions(self):
        """
        GIVEN the bifrost adapter fixtures used by this case.
        WHEN the client sends GET /v2/model/info.
        THEN inventory preserves IDs and embedding dimensions.
        """
        self.gateway.catalog = {'text-embedding-3-small': {'mode': 'embedding', 'output_vector_size': 1536}}
        response = await self.client.get('/v2/model/info')
        info = response.json()['data'][0]['model_info']
        self.assertEqual(info['id'], self.row['id'])
        self.assertEqual(info['output_vector_size'], 1536)

    async def test_cohere_uses_native_adapter_and_query_purpose(self):
        """
        GIVEN the bifrost adapter fixtures used by this case.
        WHEN the client sends POST /embeddings.
        THEN cohere uses native adapter and query purpose.
        """
        self.source.provider = 'cohere'
        self.source.endpoint = 'https://api.cohere.ai'
        result = await self.client.post('/embeddings', json={'model': self.row['id'], 'input': ['hello'],
            'metadata': {'rokorag_embedding_input_type': 'query'}})
        self.assertEqual(result.status_code, 200)
        config = json.loads(self.requests[0].content)
        self.assertEqual(config['custom_provider_config'], {'base_provider_type': 'cohere'})
        payload = json.loads(self.requests[-1].content)
        self.assertEqual(payload['extra_params']['input_type'], 'search_query')
        self.assertNotIn('metadata', payload)

    async def test_standard_provider_rejects_conflicting_endpoint(self):
        """
        GIVEN the bifrost adapter fixtures used by this case.
        WHEN self.gateway.ensure_provider() runs.
        THEN standard provider rejects conflicting endpoint.
        """
        self.source.provider = 'groq'
        await self.gateway.ensure_provider(self.source)
        self.assertEqual(json.loads(self.requests[0].content)['provider'], 'groq')
        self.source.endpoint = 'https://different.example'
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as raised:
            await self.gateway.ensure_provider(self.source)
        self.assertEqual(raised.exception.status_code, 409)

    async def test_bedrock_routes_region_with_native_key_and_no_persisted_secret(self):
        """
        GIVEN bifrost adapter with native key and no persisted secret.
        WHEN the client sends POST /embeddings.
        THEN result.status_code equals 200 and
          json.loads(config.content)['custom_provider_config'] equals
          {'base_provider_type': 'bedrock'}.
        """
        self.source.provider = 'bedrock'
        self.source.endpoint = 'https://bedrock-runtime.eu-west-1.amazonaws.com'
        self.row['provider_model_name'] = 'cohere.embed-v4:0'
        result = await self.client.post('/embeddings', json={'model': self.row['id'], 'input': ['hello'],
            'metadata': {'rokorag_embedding_input_type': 'query'}})
        self.assertEqual(result.status_code, 200)
        config, placeholder, request = self.requests
        self.assertEqual(json.loads(config.content)['custom_provider_config'], {'base_provider_type': 'bedrock'})
        self.assertEqual(json.loads(placeholder.content)['bedrock_key_config'], {'region': 'eu-west-1'})
        for administrative in (config, placeholder):
            self.assertNotIn('secret-', administrative.content.decode())
        body = json.loads(request.content)
        self.assertTrue(body['model'].endswith('/eu-west-1/cohere.embed-v4:0'))
        self.assertEqual(body['extra_params']['input_type'], 'search_query')
        self.assertEqual(request.headers['authorization'], 'Bearer secret-"-key')

    async def test_bedrock_rejects_region_override_before_key_lookup(self):
        """
        GIVEN the bifrost adapter fixtures used by this case.
        WHEN the client sends POST /embeddings.
        THEN bedrock rejects region override before key lookup.
        """
        self.source.provider = 'bedrock'
        self.source.endpoint = 'https://bedrock-runtime.eu-west-1.amazonaws.com'
        self.row['provider_model_name'] = 'us-east-1/cohere.embed-v4:0'
        result = await self.client.post('/embeddings', json={'model': self.row['id'], 'input': ['hello']})
        self.assertEqual(result.status_code, 400)
        self.credentials.resolve.assert_not_called()
        self.assertFalse(self.requests)
