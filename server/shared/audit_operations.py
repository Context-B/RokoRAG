"""Application audit operations with explicit attribution and no delivery queue."""
from contextlib import asynccontextmanager
import logging
from uuid import uuid4
from shared.native_audit import NativeAuditClient, NativeAuditError

logger = logging.getLogger(__name__)


def record_sync(context, action, outcome, reason, target='', *, required=True):
    try:
        return NativeAuditClient().submit_sync(event_uuid=str(uuid4()), operation_uuid=context.operation_id,
            action=action, outcome=outcome, reason=reason, target=target, context=context)
    except NativeAuditError:
        logger.error('Audit recording unavailable: action=%s outcome=%s', action, outcome)
        if required:
            raise


def call(context, action, target, function, *, recovery=False):
    """Audit the actual operation, before UI code catches or renders its errors."""
    record_sync(context, action, 'attempt', 'REQUESTED', target, required=not recovery)
    try:
        result = function()
    except Exception:
        record_sync(context, action, 'failed', 'OPERATION_DID_NOT_COMPLETE', target, required=False)
        raise
    try:
        record_sync(context, action, 'succeeded', 'COMPLETED', target, required=not recovery)
    except NativeAuditError:
        raise NativeAuditError('The operation completed, but its audit outcome could not be confirmed. '
                               'Inspect the result before retrying.') from None
    return result


async def record(context, action, outcome, reason, target='', *, required=True):
    try:
        return await NativeAuditClient().submit(event_uuid=str(uuid4()),
            operation_uuid=context.operation_id, action=action, outcome=outcome,
            reason=reason, target=target, context=context)
    except NativeAuditError:
        logger.error('Audit recording unavailable: action=%s outcome=%s', action, outcome)
        if required:
            raise
        return None


@asynccontextmanager
async def operation(context, action, target='', *, recovery=False):
    await record(context, action, 'attempt', 'REQUESTED', target, required=not recovery)
    try:
        yield
    except BaseException:
        await record(context, action, 'failed', 'OPERATION_DID_NOT_COMPLETE', target, required=False)
        raise
    else:
        try:
            await record(context, action, 'succeeded', 'COMPLETED', target, required=not recovery)
        except NativeAuditError:
            raise NativeAuditError('The operation completed, but its audit outcome could not be confirmed. '
                                   'Inspect the result before retrying.') from None
