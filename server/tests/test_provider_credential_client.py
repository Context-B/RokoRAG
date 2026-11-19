# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch
import grpc
from rokorag.native.v1 import provider_credential_pb2 as messages
from rokorag.native.v1 import provider_credential_pb2_grpc as services
from shared.provider_credentials import ProviderCredentialClient, ProviderCredentialError


class CredentialTransportTests(unittest.TestCase):
    def test_resolve_retries_transient_errors_only_with_bounded_backoff(self):
        """
        GIVEN provider credential client with bounded backoff.
        WHEN client.resolve() runs.
        THEN resolve retries transient errors only with bounded backoff.
        """
        class Server(services.ProviderCredentialServicer):
            calls = 0
            fail_count = 2
            code = grpc.StatusCode.UNAVAILABLE
            def Resolve(self, request, context):
                self.calls += 1
                if self.calls <= self.fail_count:
                    context.abort(self.code, 'sensitive diagnostic')
                return messages.ProviderSecret(secret=b'fixture')
        handler = Server()
        server = grpc.server(ThreadPoolExecutor(max_workers=2))
        services.add_ProviderCredentialServicer_to_server(handler, server)
        port = server.add_insecure_port('127.0.0.1:0'); server.start()
        try:
            client = ProviderCredentialClient(f'127.0.0.1:{port}')
            for code, failures, calls in [(grpc.StatusCode.UNAVAILABLE,2,3),
                                          (grpc.StatusCode.DEADLINE_EXCEEDED,9,3),
                                          (grpc.StatusCode.PERMISSION_DENIED,9,1)]:
                with self.subTest(code=code), patch('shared.provider_credentials.time.sleep') as sleep:
                    handler.calls, handler.fail_count, handler.code = 0, failures, code
                    if failures == 2:
                        self.assertEqual(client.resolve('fixture', 'https://provider.test'), 'fixture')
                    else:
                        with self.assertRaises(ProviderCredentialError) as raised:
                            client.resolve('fixture', 'https://provider.test')
                        self.assertNotIn('sensitive diagnostic', str(raised.exception))
                    self.assertEqual(handler.calls, calls)
                    self.assertEqual(sleep.call_count, calls-1)
                    if sleep.call_count:
                        self.assertTrue(.25 <= sleep.call_args_list[0].args[0] <= .5)
                        self.assertTrue(.5 <= sleep.call_args_list[1].args[0] <= 1)
        finally:
            server.stop(0).wait()

    def test_store_and_replace_use_wire_contract_without_returning_secret(self):
        """
        GIVEN the provider credential client case configured with values and server.
        WHEN server.start() runs.
        THEN response.available is true and key is absent from str().
        """
        values = {}

        class Server(services.ProviderCredentialServicer):
            def Store(self, request, context):
                values[(request.credential_id, request.endpoint)] = request.secret
                return messages.ProviderCredentialStatus(available=True)

            def Resolve(self, request, context):
                return messages.ProviderSecret(secret=values[(request.credential_id, request.endpoint)])

        server = grpc.server(ThreadPoolExecutor(max_workers=2))
        services.add_ProviderCredentialServicer_to_server(Server(), server)
        port = server.add_insecure_port('127.0.0.1:0'); server.start()
        try:
            client = ProviderCredentialClient(f'127.0.0.1:{port}')
            for key in ('fixture-key-one', 'fixture-key-two'):
                response = client.store('fixture-id', 'https://provider.test/v1', key)
                self.assertTrue(response.available)
                self.assertNotIn(key, str(response))
                self.assertEqual(client.resolve('fixture-id', 'https://provider.test/v1'), key)
        finally:
            server.stop(0).wait()

    def test_transport_error_is_sanitized(self):
        """
        GIVEN the provider credential client case configured with server.
        WHEN server.start() runs.
        THEN transport error is sanitized.
        """
        class Server(services.ProviderCredentialServicer):
            def Store(self, request, context):
                context.abort(grpc.StatusCode.UNAVAILABLE, 'fixture-secret-should-not-escape')

        server = grpc.server(ThreadPoolExecutor(max_workers=2))
        services.add_ProviderCredentialServicer_to_server(Server(), server)
        port = server.add_insecure_port('127.0.0.1:0'); server.start()
        try:
            with self.assertRaises(ProviderCredentialError) as raised:
                ProviderCredentialClient(f'127.0.0.1:{port}').store('fixture', 'https://provider.test', 'fixture-key')
            self.assertNotIn('fixture-secret', str(raised.exception))
            self.assertIn('gRPC UNAVAILABLE', str(raised.exception))
            self.assertIn('unreachable', str(raised.exception))
        finally:
            server.stop(0).wait()
