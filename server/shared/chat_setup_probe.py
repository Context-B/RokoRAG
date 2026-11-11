"""Public HTTPS verification with pinned public DNS results and no redirects."""
import http.client
import ipaddress
import json
import socket
import ssl
import time
from urllib.parse import urlsplit


class ProbeFailure(ValueError):
    pass


def public_addresses(host):
    addresses = list(dict.fromkeys(item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)))
    if not addresses or any(not ipaddress.ip_address(value).is_global for value in addresses):
        raise ProbeFailure('Public address resolves to a non-public IP. Check the Cloudflare DNS route.')
    return addresses


def verify(row, setup, fetch=None):
    checks = []
    deadline = time.monotonic() + 25
    def remaining():
        value = deadline - time.monotonic()
        if value <= 0:
            raise TimeoutError()
        return min(8, value)
    def passed(label):
        checks.append({'label': label, 'ok': True})
    stage = 'Public DNS'
    tested_url = row['public_origin'] + '/.well-known/rokorag-setup/' + str(setup['attempt'])
    try:
        origin = row['public_origin']
        host = urlsplit(origin).hostname
        if fetch is None:
            addresses = public_addresses(host)
            passed('Public DNS resolved')
            def fetch(path):
                connection = http.client.HTTPSConnection(host, timeout=remaining(), context=ssl.create_default_context())
                # Keep TLS SNI and hostname verification while connecting only to
                # the already validated public address (no DNS rebinding).
                def connect(address, timeout, source_address=None):
                    for index, ip in enumerate(addresses):
                        try:
                            return socket.create_connection((ip, 443), remaining())
                        except OSError:
                            if index == len(addresses) - 1:
                                raise
                connection._create_connection = connect
                try:
                    connection.connect()
                    stream = connection.sock
                    stream.settimeout(remaining())
                    connection.request('GET', path, headers={'Accept': 'application/json', 'Cache-Control': 'no-cache'})
                    response = connection.getresponse()
                    if response.status != 200:
                        if response.getheader('X-RokoRAG-Setup-Error') == 'backend_unavailable':
                            repair = 'The RokoRAG verification backend is unavailable. Check the backend service, database configuration and migrations.'
                        elif response.status >= 500:
                            repair = 'The public endpoint returned a server failure. Check RokoRAG service logs and tunnel origin connectivity; this does not establish a Path filter problem.'
                        elif response.status == 404:
                            repair = 'Check the route hostname, service destination and complete Path filter. If they match, check that the updated MCP service is deployed or retry an expired attempt.'
                        else:
                            repair = 'Check the public route and access policies.'
                        correlation = response.getheader('X-Request-ID')
                        if isinstance(correlation, str) and correlation and len(correlation) <= 128 and all(c.isalnum() or c in '-_' for c in correlation):
                            repair += ' Request ID: ' + correlation
                        raise ProbeFailure(f'Public route returned HTTP {response.status}. {repair}')
                    data = bytearray()
                    while len(data) <= 32768 and not response.isclosed():
                        stream.settimeout(remaining())
                        chunk = response.read1(32769 - len(data))
                        if not chunk:
                            break
                        data.extend(chunk)
                    if len(data) > 32768:
                        raise ProbeFailure('Response exceeded the discovery size limit.')
                    return json.loads(data)
                finally:
                    connection.close()
        stage = 'HTTPS and RokoRAG routing'
        result = fetch('/.well-known/rokorag-setup/' + str(setup['attempt']))
        if result != {'challenge': str(setup['challenge'])}:
            raise ProbeFailure('The public address did not reach this RokoRAG setup attempt. Check the hostname route.')
        passed('HTTPS and route to this RokoRAG installation verified')
        stage = 'OAuth protected-resource discovery'
        tested_url = origin + '/.well-known/oauth-protected-resource/mcp'
        resource = fetch('/.well-known/oauth-protected-resource/mcp')
        if resource.get('resource') != origin + '/mcp' or origin not in resource.get('authorization_servers', []):
            raise ProbeFailure('OAuth resource or authorization-server address does not match the saved public address.')
        passed('OAuth protected-resource discovery verified')
        stage = 'OAuth authorization-server discovery'
        tested_url = origin + '/.well-known/oauth-authorization-server'
        metadata = fetch('/.well-known/oauth-authorization-server')
        for field, path in {'issuer': '', 'authorization_endpoint': '/oauth/authorize',
                            'token_endpoint': '/oauth/token', 'registration_endpoint': '/oauth/register'}.items():
            if metadata.get(field, '').rstrip('/') != origin + path:
                raise ProbeFailure(f'OAuth {field} does not match the public address. Check Native configuration.')
        if 'S256' not in metadata.get('code_challenge_methods_supported', []):
            raise ProbeFailure('OAuth discovery does not advertise PKCE S256.')
        passed('OAuth authorization and automatic registration metadata verified')
        return checks, True
    except ssl.SSLCertVerificationError:
        reason = 'The public HTTPS certificate could not be verified. Check its hostname, expiry, and certificate chain.'
    except socket.gaierror:
        reason = 'The public hostname could not be resolved. Check Cloudflare DNS.'
    except (TimeoutError, socket.timeout):
        reason = 'The public route timed out. Authentication has not been verified.'
    except ProbeFailure as error:
        reason = str(error)
    except (ValueError, TypeError, AttributeError):
        reason = 'The endpoint did not return the expected OAuth JSON. Check the hostname route and Cloudflare access policies.'
    except OSError:
        reason = 'Could not establish the public HTTPS connection. Check DNS, TLS and network access.'
    checks.append({'label': stage + ': ' + reason + ' Requested URL: ' + tested_url,
                   'ok': False, 'url': tested_url})
    return checks, False
