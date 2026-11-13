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
    def __init__(self, message, category='AUDIT_PROTOCOL_ERROR'):
        super().__init__(message)
        self.category = category


def _submission_error(error):
    code = error.code()
    if code == grpc.StatusCode.UNAUTHENTICATED:
        category, message = 'AUDIT_AUTHENTICATION_FAILED', 'Native rejected the application identity. Verify pairing in setup.'
    elif code == grpc.StatusCode.PERMISSION_DENIED:
        category, message = 'AUDIT_ACCESS_DENIED', 'Audit requests were denied. Check the Native gateway route and application authorization.'
    elif code == grpc.StatusCode.UNIMPLEMENTED:
        category, message = 'AUDIT_PROTOCOL_ERROR', 'The audit endpoint is unavailable. Use matching Native and Docker releases.'
    elif code == grpc.StatusCode.UNAVAILABLE and error.details() == 'Windows audit recording could not be confirmed.':
        category, message = 'AUDIT_RECORDING_UNAVAILABLE', 'Native could not confirm Windows audit recording. Check the Windows audit channel and service-account permissions.'
    elif code in {grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED}:
        category, message = 'AUDIT_CONNECTIVITY_FAILED', 'The audit request could not be confirmed through the Native gateway. Check connectivity and Native availability.'
    else:
        category, message = 'AUDIT_PROTOCOL_ERROR', 'Native rejected the audit request. Check that Native and Docker use matching releases.'
    return NativeAuditError(f'{message} (gRPC {code.name}; recording may be uncertain.)', category)


class NativeAuditClient:
    def __init__(self, address=None):
        self.address = address or os.environ.get('NATIVE_AGENT_GRPC_ADDRESS', 'native-gateway:7445')
        _require_gateway_address(self.address)

    def submit_sync(self, *, event_uuid, operation_uuid, action, outcome, reason, target='', context, keycloak=None):
        event_id = str(UUID(str(event_uuid)))
        if str(operation_uuid) != context.operation_id:
            raise ValueError('Audit operation does not match its identity context')
        request = audit_pb2.SubmitAuditRequest(event_uuid=event_id, operation_uuid=context.operation_id,
            action=action, outcome=outcome, reason=reason, target=target, keycloak=keycloak)
        try:
            with grpc.insecure_channel(self.address, options=(
                    ('grpc.default_authority', 'localhost'), ('grpc.enable_retries', 0))) as channel:
                response = audit_pb2_grpc.AuditStub(channel).Submit(request, timeout=5, metadata=context.metadata())
        except grpc.RpcError as error:
            raise _submission_error(error) from None
        if response.event_uuid != event_id:
            raise NativeAuditError('Native returned an unexpected audit acknowledgement.')
        if keycloak is not None and response.source_event_id != keycloak.event_id:
            raise NativeAuditError('Native did not confirm Keycloak source metadata. Install the matching Native release.')
        return response.event_uuid

    async def submit(self, *, event_uuid, operation_uuid, action, outcome, reason, target='', context=None):
        event_id = str(UUID(str(event_uuid)))
        request = audit_pb2.SubmitAuditRequest(
            event_uuid=event_id, operation_uuid=str(UUID(str(operation_uuid))),
            action=action, outcome=outcome, reason=reason, target=target)
        if context is not None and str(operation_uuid) != context.operation_id:
            raise ValueError("Audit operation does not match its identity context")
        try:
            async with grpc.aio.insecure_channel(self.address, options=(
                    ('grpc.default_authority', 'localhost'), ('grpc.enable_retries', 0))) as channel:
                response = await audit_pb2_grpc.AuditStub(channel).Submit(request, timeout=5, metadata=context.metadata() if context else ())
        except grpc.RpcError as error:
            raise _submission_error(error) from None
        if response.event_uuid != event_id:
            raise NativeAuditError('Native returned an unexpected audit acknowledgement.')
        return response.event_uuid
