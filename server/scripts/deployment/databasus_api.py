"""Databasus 3.67.2 API adapter; credentials travel over Docker stdin only.

The host service deliberately does not publish a Databasus management port or
mount the Docker socket in an application container. No request path or command
is accepted from the browser.
"""
import http.client
import io
import json
import re
import subprocess
import threading
from urllib.parse import urlencode

VERSION = '3.67.2'
MAX_RESPONSE = 8 * 1024 * 1024


class ApiError(ValueError):
    def __init__(self, status, code):
        self.status = status
        self.code = code if re.fullmatch(r'[a-z_]{1,80}', str(code)) else 'request_failed'
        # Upstream details may contain connection strings or credentials.
        super().__init__(f'Databasus request failed ({status}, {self.code}).')


class _Socket:
    def __init__(self, data):
        self.data = data

    def makefile(self, *args):
        return io.BytesIO(self.data)


class DockerTransport:
    def __init__(self, docker, task):
        self.docker, self.task = docker, task

    def __call__(self, method, path, payload, token):
        if method not in {'GET', 'POST', 'PUT', 'DELETE'} or not path.startswith('/api/v1/'):
            raise ValueError('Invalid internal backup request.')
        if any(ord(c) < 32 or ord(c) > 126 for c in path + token):
            raise ValueError('Invalid internal backup request.')
        data = json.dumps(payload).encode() if payload is not None else b''
        headers = [f'{method} {path} HTTP/1.1', 'Host: localhost:4005',
                   'Connection: close', 'Content-Type: application/json',
                   f'Content-Length: {len(data)}']
        if token:
            headers.append('Authorization: Bearer ' + token)
        request = ('\r\n'.join(headers) + '\r\n\r\n').encode() + data
        command = self.docker.command(['exec', '-i', self.task, 'bash', '-c',
            'exec 3<>/dev/tcp/127.0.0.1/4005; cat >&3; '
            f'head -c {MAX_RESPONSE + 65536} <&3'])
        try:
            result = subprocess.run(command, input=request, capture_output=True, timeout=45)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError('Databasus is not responding.') from None
        if result.returncode or len(result.stdout) >= MAX_RESPONSE + 65536:
            raise ValueError('Databasus returned an invalid response.')
        try:
            response = http.client.HTTPResponse(_Socket(result.stdout))
            response.begin()
            body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise ValueError('Databasus response is too large.')
            value = json.loads(body) if body else {}
        except (http.client.HTTPException, ValueError):
            raise ValueError('Databasus returned an invalid response.') from None
        if response.status >= 400:
            raise ApiError(response.status, value.get('code', 'request_failed'))
        return value

    def download(self, token, destination, max_bytes, timeout=3600):
        """Stream one restore set without putting its bearer token in argv."""
        path = '/api/v1/physical-restore-sets?' + urlencode({'token': token})
        command = self.docker.command(['exec', '-i', self.task, 'bash', '-c',
            'exec 3<>/dev/tcp/127.0.0.1/4005; cat >&3; cat <&3'])
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        timer = threading.Timer(timeout, process.kill)
        timer.start()
        class StreamSocket:
            def makefile(self, *args):
                return process.stdout
        try:
            request = f'GET {path} HTTP/1.1\r\nHost: localhost:4005\r\nConnection: close\r\n\r\n'
            process.stdin.write(request.encode())
            process.stdin.close()
            response = http.client.HTTPResponse(StreamSocket())
            response.begin()
            if response.status != 200:
                raise ValueError('Databasus could not supply the requested physical restore set.')
            count = 0
            with open(destination, 'xb') as output:
                while data := response.read(1024 * 1024):
                    count += len(data)
                    if count > max_bytes:
                        raise ValueError('The restore archive exceeds the available disk budget.')
                    output.write(data)
            if process.wait(timeout=10) != 0:
                raise ValueError('The restore archive download was interrupted.')
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()
            if not process.stdin.closed:
                process.stdin.close()


class Client:
    def __init__(self, transport, credentials):
        self.transport, self.credentials = transport, credentials
        self.token = ''

    def public(self, method, path, payload=None):
        return self.transport(method, '/api/v1' + path, payload, '')

    def check_version(self):
        if self.public('GET', '/system/version').get('version', '').removeprefix('v') != VERSION:
            raise ValueError('The backup integration requires Databasus ' + VERSION + '.')

    def sign_in(self):
        session = self.public('POST', '/sessions', self.credentials)
        if not session.get('token'):
            raise ValueError('Databasus requires interactive sign-in. Integration authorization must be renewed.')
        self.token = session['token']

    def request(self, method, path, payload=None):
        if not self.token:
            self.sign_in()
        try:
            return self.transport(method, '/api/v1' + path, payload, self.token)
        except ApiError as error:
            if error.status != 401:
                raise
            self.sign_in()
            return self.transport(method, '/api/v1' + path, payload, self.token)

    def pages(self, path, **query):
        """Never mistake the first page for a complete resource inventory."""
        seen = set()
        while True:
            page = self.request('GET', path + '?' + urlencode(query | {'limit': 100}))
            yield from page['items']
            cursor = page.get('nextCursor')
            if not cursor:
                return
            if cursor in seen:
                raise ValueError('Databasus returned a repeated pagination cursor.')
            seen.add(cursor)
            query['after'] = cursor


def physical_policy(storage_id, hour='02:00', days=7, wal_limit_mb=10240):
    if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', hour):
        raise ValueError('Choose a backup time in UTC (HH:MM).')
    if type(days) is not int or not 7 <= days <= 365:
        raise ValueError('Keep between 7 and 365 days of recovery history.')
    # Databasus retains chains, not a duration. One extra daily full chain keeps
    # the preceding base backup needed to cover the start of the requested day.
    return dict(isBackupsEnabled=True, storageId=storage_id, encryption='ENCRYPTED', settings=dict(
        type='PHYSICAL', fullBackupSchedule=dict(type='DAILY', timeOfDay=hour),
        incrementalBackupSchedule=dict(type='HOURLY'),
        retention=dict(policy='CHAINS', chainsCount=days + 1, fullBackups=None),
        walLagThresholdBytes=int(wal_limit_mb) * 1024 * 1024,
        notificationTriggers=['BACKUP_FAILED', 'CHAIN_BROKEN', 'WAL_GAP']))
