"""Host maintenance uses the same enrolled mTLS application identity as key access."""
import logging
from urllib.parse import urlsplit
from uuid import uuid4
import grpc
from deployment.swarm.native_credentials import identity_directory
from rokorag.native.v1 import audit_pb2, audit_pb2_grpc
from shared.native_audit import NativeAuditError

logger = logging.getLogger(__name__)


def record(config, context, action, outcome, reason, target='', *, required=True):
    try:
        identity = config['native_pairing']['identity']
        directory = identity_directory(config)
        host = urlsplit(identity['endpoint']).hostname
        if not host:
            raise ValueError('Missing Native host')
        address = f'[{host}]:7444' if ':' in host else host + ':7444'
        tls = grpc.ssl_channel_credentials(identity['root'].encode(),
            (directory / 'key.pem').read_bytes(), (directory / 'client.pem').read_bytes())
        event_id = str(uuid4())
        request = audit_pb2.SubmitAuditRequest(event_uuid=event_id, operation_uuid=context.operation_id,
            action=action, outcome=outcome, reason=reason, target=target)
        with grpc.secure_channel(address, tls, options=(
                ('grpc.ssl_target_name_override', identity['server_name']), ('grpc.enable_retries', 0))) as channel:
            response = audit_pb2_grpc.AuditStub(channel).Submit(request, timeout=5, metadata=context.metadata())
        if response.event_uuid != event_id:
            raise ValueError('Unexpected audit acknowledgement')
    except (grpc.RpcError, KeyError, OSError, ValueError):
        logger.error('Host audit recording unavailable: action=%s outcome=%s', action, outcome)
        if required:
            raise NativeAuditError('Native did not confirm host audit recording. Inspect the operation before retrying.') from None
