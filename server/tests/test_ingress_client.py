import io
import json
from unittest.mock import Mock, patch

import pytest

from shared.ingress_client import call


def response_socket(status=200, body=b'{}'):
    sock = Mock()
    sock.makefile.return_value = io.BytesIO(
        f'HTTP/1.1 {status} Response\r\nContent-Length: {len(body)}\r\n\r\n'.encode() + body)
    return sock


@pytest.mark.parametrize('status,body,error', [
    (200, b'{"active": null}', None),
    (400, b'{"error": "Invalid HTTPS configuration"}', ValueError),
    (200, b'invalid json', json.JSONDecodeError),
])
def test_real_connection_closes_after_response(status, body, error):
    """
    GIVEN ingress client with the supplied status, body, error cases.
    WHEN pytest.raises() runs.
    THEN error is raised and call() equals {'active': None}.
    """
    sock = response_socket(status, body)
    with patch('shared.ingress_client.socket', Mock(socket=Mock(return_value=sock))):
        if error:
            with pytest.raises(error):
                call('status', path='/test/control.sock')
        else:
            assert call('status', path='/test/control.sock') == {'active': None}
    sock.connect.assert_called_once_with('/test/control.sock')
    sock.close.assert_called_once()


def test_real_connection_closes_when_connect_fails():
    """
    GIVEN the ingress client scenario where connect fails.
    WHEN pytest.raises() runs.
    THEN real connection closes when connect fails.
    """
    sock = response_socket()
    sock.connect.side_effect = OSError('Socket unavailable')
    with patch('shared.ingress_client.socket', Mock(socket=Mock(return_value=sock))):
        with pytest.raises(OSError, match='Socket unavailable'):
            call('status')
    sock.close.assert_called_once()
