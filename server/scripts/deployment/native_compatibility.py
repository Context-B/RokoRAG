"""Compatibility on verified protocol 3 TLS connections."""
from scripts.deployment.release_artifacts import is_release, read_manifest
from shared.native_enrollment import Client
import socket
import ssl

def check_metadata(root, metadata):
    if not is_release(root):
        return
    manifest = read_manifest(root)
    expected = manifest.get('compatibility', {})
    if not expected.get('nativeRelease') or type(expected.get('deploymentProtocol')) is not int:
        raise ValueError('This bundle lacks Native compatibility metadata. Build or download a newer complete bundle.')
    if (not isinstance(metadata, dict) or metadata.get('agent') != 'rokorag-native-agent'
            or not isinstance(metadata.get('release'), str)
            or metadata['release'].split('+', 1)[0] != expected['nativeRelease']
            or type(metadata.get('protocol_version')) is not int
            or metadata['protocol_version'] != expected['deploymentProtocol']):
        actual = metadata.get('release', 'unknown') if isinstance(metadata, dict) else 'unknown'
        raise ValueError(f'Native version {actual!r} is incompatible with Docker release {manifest["version"]}. '
                         f'Required Native release: {expected["nativeRelease"]}; '
                         f'deployment protocol: {expected["deploymentProtocol"]}. '
                         'Install/start Native from the matching release bundle before retrying.')


def check_remote(root, identity):
    try:
        metadata = Client(identity, authenticate=False).request('GET', 'version')
    except OSError as error:
        reason = ('hostname could not be resolved' if isinstance(error, socket.gaierror) else
                  'timed out' if isinstance(error, TimeoutError) else
                  'refused' if isinstance(error, ConnectionRefusedError) else
                  'TLS negotiation failed' if isinstance(error, ssl.SSLError) else 'network connection failed')
        raise ValueError(f"Native connection {reason} at {identity['endpoint']}. Check the endpoint, service and firewall.") from None
    check_metadata(root, metadata)
    return metadata
