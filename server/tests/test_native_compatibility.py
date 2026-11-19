import json
import socket
import ssl
from unittest.mock import patch
import pytest
from scripts.deployment.native_compatibility import check_metadata, check_remote

@pytest.fixture
def release(tmp_path):
    (tmp_path / 'release-manifest.json').write_text(json.dumps({
        'schemaVersion': 1, 'platform': 'linux/amd64', 'version': 'dev-build', 'images': {},
        'compatibility': {'nativeRelease': '2.0.0', 'deploymentProtocol': 2}}))
    return tmp_path

def test_source_release_and_protocol_compatibility(release):
    """
    GIVEN the native compatibility case configured with metadata.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    metadata = {'agent': 'rokorag-native-agent', 'release': '2.0.0+commit', 'protocol_version': 2}
    check_metadata(release, metadata)
    check_metadata(release, {**metadata, 'release': '2.0.0+different-build'})
    for changed in ({'release': '1.0.0'}, {'protocol_version': 1}, {'protocol_version': True}, {'agent': 'other'}):
        with pytest.raises(ValueError, match='incompatible'):
            check_metadata(release, {**metadata, **changed})

def test_version_query_uses_verified_public_connection(release):
    """
    GIVEN the native compatibility case configured with identity and metadata.
    WHEN check_remote() runs.
    THEN version query uses verified public connection.
    """
    identity = {'endpoint': 'https://native.test:7446', 'root': 'pinned root', 'server_name': 'logical name'}
    metadata = {'agent': 'rokorag-native-agent', 'release': '2.0.0', 'protocol_version': 2}
    with patch('scripts.deployment.native_compatibility.Client') as client:
        client.return_value.request.return_value = metadata
        assert check_remote(release, identity) == metadata
        client.assert_called_once_with(identity, authenticate=False)
        client.return_value.request.assert_called_once_with('GET', 'version')

@pytest.mark.parametrize('error,message', [
    (socket.gaierror('private'), 'hostname could not be resolved'),
    (TimeoutError('private'), 'timed out'), (ConnectionRefusedError('private'), 'refused'),
    (ssl.SSLError('private'), 'TLS negotiation failed'), (OSError('private'), 'network connection'),
])
def test_transport_errors_are_actionable_without_echoing_sensitive_content(release, error, message):
    """
    GIVEN native compatibility with the supplied error, message cases.
    WHEN pytest.raises() runs.
    THEN transport errors are actionable without echoing sensitive content.
    """
    with patch('scripts.deployment.native_compatibility.Client') as client:
        client.return_value.request.side_effect = error
        with pytest.raises(ValueError, match=message) as raised:
            check_remote(release, {'endpoint': 'https://native.test:7446'})
        assert 'private' not in str(raised.value)
