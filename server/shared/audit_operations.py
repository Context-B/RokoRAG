"""Submit attributed events to Native and report unconfirmed writes in service logs.

record and record_sync send one event over gRPC. call and operation wrap
protected work. Only routine indexing can downgrade a required Windows
recording failure. No fallback writes are replayed into the audit channel.
"""
from contextlib import asynccontextmanager
import logging
from threading import Lock
from uuid import uuid4
from shared.native_audit import NativeAuditClient, NativeAuditError

logger = logging.getLogger(__name__)

# Only static descriptions are safe for the ordinary application log. Native
# audit messages can contain user identities, session IDs and document paths.
_INDEX_MESSAGES = {
    'index.start': 'Start an indexing job',
    'index.complete': 'Finish an indexing job',
    'index.activate': 'Activate a rebuilt index',
}
_JOB_ROUTES = {
    'first_full_index': 'Request the first full index',
    'full_reindex': 'Request a full reindex',
    'update_index': 'Request an index update',
    'resume_bulk_index_job': 'Resume an indexing job',
    'cancel_bulk_index_job': 'Cancel an indexing job',
}
_recovery_lock = Lock()
_recovery_pending = False


def _unconfirmed(error, action, outcome, operation_id, event_id, required, summary):
    """Return whether the caller must stop, logging only safe codes and UUIDs.

    Native distinguishes a recording failure from rejected identities, gateway
    outages and protocol errors. Only the first permits a new fallback.
    """
    global _recovery_pending
    if summary and error.category == 'AUDIT_RECORDING_UNAVAILABLE':
        with _recovery_lock:
            _recovery_pending = True
        logger.warning(
            'Windows audit recording unconfirmed. Application log fallback: %s. '
            'action=%s outcome=%s operation_id=%s event_id=%s reason=%s',
            summary, action, outcome, operation_id, event_id, error.category)
        return False
    logger.error('Audit recording unavailable: action=%s outcome=%s', action, outcome)
    return required


def _confirmed():
    """Report the next confirmed submission once per process after a fallback."""
    global _recovery_pending
    with _recovery_lock:
        if not _recovery_pending:
            return
        _recovery_pending = False
    # The standard service logger may only collect warnings and errors. Keep
    # the end of the outage visible alongside its original warning.
    logger.warning('Windows audit recording confirmed again after application log fallback.')


def record_sync(context, action, outcome, reason, target='', *, required=True):
    """Submit a synchronous event and return its UUID, or None for tolerated failures."""
    event_id = str(uuid4())
    try:
        result = NativeAuditClient().submit_sync(event_uuid=event_id, operation_uuid=context.operation_id,
            action=action, outcome=outcome, reason=reason, target=target, context=context)
    except NativeAuditError as error:
        if _unconfirmed(error, action, outcome, context.operation_id, event_id, required, _INDEX_MESSAGES.get(action)):
            raise
        return None
    _confirmed()
    return result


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


async def record(context, action, outcome, reason, target='', *, required=True, route_name=None):
    """Return the confirmed UUID or None for a tolerated failure.

    Only job routes may opt in. The same index.request code also covers
    protected configuration changes that still require confirmation.
    """
    event_id = str(uuid4())
    try:
        result = await NativeAuditClient().submit(event_uuid=event_id,
            operation_uuid=context.operation_id, action=action, outcome=outcome,
            reason=reason, target=target, context=context)
    except NativeAuditError as error:
        summary = _JOB_ROUTES.get(route_name) if action == 'index.request' else None
        if _unconfirmed(error, action, outcome, context.operation_id, event_id, required, summary):
            raise
        return None
    _confirmed()
    return result


@asynccontextmanager
async def operation(context, action, target='', *, recovery=False):
    """Wrap async work in attempt and outcome events, tolerating outages for recovery."""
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
