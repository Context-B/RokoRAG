# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Purpose-scoped Native provider credential client; never falls back to environment keys."""
import os
import random
import time
import grpc
from shared.native_agent import _require_gateway_address
from rokorag.native.v1 import provider_credential_pb2 as messages
from rokorag.native.v1 import provider_credential_pb2_grpc as services


class ProviderCredentialError(RuntimeError):
    pass


class ProviderCredentialClient:
    def __init__(self, address=None, *, audit_context=None):
        self.audit_context = audit_context
        self.address = address or os.environ.get('NATIVE_AGENT_GRPC_ADDRESS', 'native-gateway:7445')
        _require_gateway_address(self.address)

    def call(self, operation, credential_id, endpoint):
        return self._request(operation, messages.ProviderCredentialRequest(
            credential_id=str(credential_id), endpoint=endpoint))

    def store(self, credential_id, endpoint, key):
        request = messages.StoreProviderCredentialRequest(
            credential_id=str(credential_id), endpoint=endpoint, secret=key.encode('utf-8'))
        try:
            return self._request('Store', request)
        finally:
            request.ClearField('secret')

    def _request(self, operation, request):
        try:
            with grpc.insecure_channel(self.address, options=(('grpc.default_authority', 'localhost'),)) as channel:
                stub = services.ProviderCredentialStub(channel)
                for attempt in range(3 if operation == 'Resolve' else 1):
                    try:
                        return getattr(stub, operation)(request, timeout=5, metadata=self.audit_context.metadata() if self.audit_context else ())
                    except grpc.RpcError as error:
                        if (operation != 'Resolve' or attempt == 2 or error.code() not in
                                {grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED,
                                 grpc.StatusCode.RESOURCE_EXHAUSTED}):
                            raise
                        delay = .5 * (2 ** attempt)
                        time.sleep(random.uniform(delay / 2, delay))
        except grpc.RpcError as error:
            code = error.code()
            reasons = {
                grpc.StatusCode.UNAVAILABLE: 'Native provider credential service is unreachable. Check Native App and gateway connectivity.',
                grpc.StatusCode.DEADLINE_EXCEEDED: 'Native provider credential lookup timed out.',
                grpc.StatusCode.PERMISSION_DENIED: 'Native denied this workload access to the provider credential.',
                grpc.StatusCode.UNAUTHENTICATED: 'Native could not authenticate this workload.',
                grpc.StatusCode.NOT_FOUND: 'Native has no provider credential for this source and endpoint. Enter the key in Pipeline Config.',
                grpc.StatusCode.UNIMPLEMENTED: 'Native does not implement the provider credential operation. Update or restart Native App.',
                grpc.StatusCode.INVALID_ARGUMENT: 'Native rejected the provider credential reference or endpoint.',
                grpc.StatusCode.FAILED_PRECONDITION: 'Native has no usable provider credential for this endpoint. Enter or replace the key in Pipeline Config.',
            }
            reason = reasons.get(code, 'Native provider credential operation failed.')
            # RPC details can contain credentials; expose only the status and our own text.
            raise ProviderCredentialError(f'{reason} (gRPC {code.name})') from None

    def resolve(self, credential_id, endpoint):
        result = self.call('Resolve', credential_id, endpoint)
        if not result.secret:
            raise ProviderCredentialError('Provider credential is unavailable.')
        return result.secret.decode('utf-8')
