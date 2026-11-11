"""Untrusted desktop-client label used only to separate setup evidence."""
from contextvars import ContextVar

_client = ContextVar('rokorag_local_client', default='claude')


def current():
    return _client.get()


class ClientLabelMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        label = 'claude'
        if scope['type'] == 'http':
            for key, value in scope.get('headers', []):
                if key.lower() == b'x-rokorag-local-client' and value == b'chatgpt':
                    label = 'chatgpt'
                    break
        token = _client.set(label)
        try:
            await self.app(scope, receive, send)
        finally:
            _client.reset(token)
