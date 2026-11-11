"""Fixed, private backup-management socket; no Docker access in Console."""
from shared.ingress_client import call as request

SOCKET = '/run/rokorag-backups/control.sock'


def call(action, payload=None):
    if action not in {'status', 'configure', 'backup', 'test-notification', 'verify', 'connect', 'package', 'generate-key', 'verify-key'}:
        raise ValueError('Unknown backup operation.')
    return request(action, payload, path=SOCKET, timeout=120 if action == 'verify-key' else 15)
