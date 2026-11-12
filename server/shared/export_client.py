"""Fixed private socket for the replacement export workflow."""
from shared.ingress_client import call as request


def call(action, payload=None):
    if action not in {'status', 'configure', 'backup', 'disable', 'smtp', 'test-notification', 'cancel-delivery', 'cancel-backup'}:
        raise ValueError('Unknown export operation.')
    return request(action, payload, path='/run/rokorag-exports/control.sock', timeout=30)
