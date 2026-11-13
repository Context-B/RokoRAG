"""Confirmed Docker-to-Native auditing through the private application gateway.

Codes and target identifiers must never contain secrets or request bodies.
A timeout/failure can occur after recording; this client never retries.
"""
import os
from uuid import UUID

import grpc

from shared.native_agent import _require_gateway_address
from rokorag.native.v1 import audit_pb2, audit_pb2_grpc


class NativeAuditError(RuntimeError):
    """Submission failed; delivery may be uncertain."""


class NativeAuditClient:
    def __init__(self, address=None):
        self.address = address or os.environ.get('NATIVE_AGENT_GRPC_ADDRESS', 'native-gateway:7445')
        _require_gateway_address(self.address)

    async def submit(self, *, event_uuid, operation_uuid, action, outcome, reason, target=''):
        event_id = str(UUID(str(event_uuid)))
        request = audit_pb2.SubmitAuditRequest(
            event_uuid=event_id, operation_uuid=str(UUID(str(operation_uuid))),
            action=action, outcome=outcome, reason=reason, target=target)
        try:
            async with grpc.aio.insecure_channel(self.address, options=(
                    ('grpc.default_authority', 'localhost'), ('grpc.enable_retries', 0))) as channel:
                response = await audit_pb2_grpc.AuditStub(channel).Submit(request, timeout=5)
        except grpc.RpcError as error:
            raise NativeAuditError(f'Audit submission failed (gRPC {error.code().name}); '
                                   'recording may be uncertain. No retry was attempted.') from None
        if response.event_uuid != event_id:
            raise NativeAuditError('Native returned an unexpected audit acknowledgement.')
        return response.event_uuid
