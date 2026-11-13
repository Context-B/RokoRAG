"""Fixed private socket for the replacement export workflow."""
from shared.ingress_client import call as request


def call(action, payload=None, *, audit_context=None):
    if action not in {'status', 'configure', 'backup', 'disable', 'smtp', 'test-notification', 'cancel-delivery', 'cancel-backup'}:
        raise ValueError('Unknown export operation.')
    body = dict(payload or {})
    if audit_context is not None:
        body['_audit_context'] = audit_context.snapshot()
    return request(action, body, path='/run/rokorag-exports/control.sock', timeout=30)
