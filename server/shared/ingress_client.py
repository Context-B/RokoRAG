"""Fixed host-management protocol over a mounted Unix socket."""
import http.client
import json
import socket
from contextlib import closing

SOCKET = '/run/rokorag-ingress/control.sock'


class Connection(http.client.HTTPConnection):
    def __init__(self, path=SOCKET):
        super().__init__('localhost', timeout=15)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def call(action, payload=None, path=SOCKET, timeout=15):
    with closing(Connection(path)) as connection:
        connection.timeout = timeout
        connection.request('POST', '/' + action, json.dumps(payload or {}), {'Content-Type': 'application/json'})
        response = connection.getresponse()
        value = json.loads(response.read(65536))
        if response.status >= 400:
            raise ValueError(value.get('error', 'HTTPS operation failed.'))
        return value
