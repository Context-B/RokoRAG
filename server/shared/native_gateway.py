"""Application HTTP transport through the private Native gateway; no pairing secrets."""
import http.client
import os
from urllib.parse import urlsplit
from .native_enrollment import Client


class GatewayClient(Client):
    def __init__(self):
        address = os.environ.get('ROKORAG_NATIVE_GATEWAY_URL', '')
        parsed = urlsplit(address)
        if parsed.scheme != 'http' or not parsed.hostname or parsed.username or parsed.path not in ('', '/'):
            raise ValueError('Native gateway is not configured. Rerun setup.')
        self.identity = {'endpoint': address}
        self.address = parsed

    def connection(self):
        return http.client.HTTPConnection(self.address.hostname, self.address.port or 80, timeout=15)

    def exchange_stream(self, method, path, destination, *, headers, block_size=1024 * 1024, progress=None):
        connection = self.connection()
        try:
            connection.request(method, path, headers=headers)
            response = connection.getresponse()
            metadata = {key.lower(): value for key, value in response.getheaders()}
            if response.status not in (200, 206):
                return response.status, metadata, response.read(1024 * 1024), 0
            written = 0
            while block := response.read(block_size):
                destination.write(block)
                written += len(block)
                if progress:
                    progress(written)
            return response.status, metadata, b'', written
        finally:
            connection.close()
