"""Check GHCR upload authorization using Docker's saved credentials."""
import base64
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RegistryHTTPError(RuntimeError):
    def __init__(self, method, status):
        self.status = status
        hint = ('Check Docker login, write:packages, organization SSO and package access.'
                if status in {401, 403} else 'The registry could not complete the request.')
        super().__init__(f'GHCR {method} returned HTTP {status}. {hint}')


def credentials(interactive=False):
    try:
        return saved_credentials()
    except RuntimeError:
        if not interactive or not sys.stdin.isatty():
            raise
    print('Docker GHCR login is required. Use your personal GitHub username and classic PAT.')
    try:
        username = input('GitHub username: ').strip()
        if not username:
            raise RuntimeError('GitHub username is required.')
        secret = getpass.getpass('GitHub PAT (hidden): ')
        if not secret:
            raise RuntimeError('GitHub PAT is required.')
        result = subprocess.run(['docker', 'login', 'ghcr.io', '--username', username, '--password-stdin'],
                                input=secret + '\n', capture_output=True, text=True, timeout=60)
        secret = None
        if result.returncode:
            raise RuntimeError('Docker GHCR login failed. Check the PAT and organization SSO authorization.')
    except (EOFError, OSError, subprocess.SubprocessError):
        raise RuntimeError('Docker GHCR login could not complete. Run docker login ghcr.io manually.') from None
    return saved_credentials()


def saved_credentials():
    hint = 'Run docker login ghcr.io -u YOUR_GITHUB_USERNAME using a classic PAT with write:packages.'
    try:
        directory = Path(os.environ.get('DOCKER_CONFIG') or Path.home() / '.docker')
        config = json.loads((directory / 'config.json').read_text(encoding='utf-8-sig'))
        helper = config.get('credHelpers', {}).get('ghcr.io') or config.get('credsStore')
        if helper:
            if not re.fullmatch(r'[A-Za-z0-9_.-]+', helper):
                raise ValueError('Invalid credential helper name')
            result = subprocess.run(['docker-credential-' + helper, 'get'], input='ghcr.io',
                                    capture_output=True, text=True, timeout=30)
            if result.returncode:
                raise ValueError('Credential helper failed')
            value = json.loads(result.stdout)
            username, secret = value['Username'], value['Secret']
        else:
            value = config.get('auths', {}).get('ghcr.io', {})
            username, secret = base64.b64decode(value['auth'], validate=True).decode().split(':', 1)
        if not username or not secret or username == '<token>':
            raise ValueError('Classic PAT login required')
        return 'Basic ' + base64.b64encode(f'{username}:{secret}'.encode()).decode()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        # Credential helper errors can contain secrets; never forward their output.
        raise RuntimeError('Cannot read Docker credentials for ghcr.io. ' + hint) from None


def request(url, authorization, method='GET'):
    if urlsplit(url).scheme != 'https' or urlsplit(url).netloc != 'ghcr.io':
        raise RuntimeError('Refusing registry authentication outside https://ghcr.io.')
    req = Request(url, headers={'Authorization': authorization}, method=method,
                  data=b'' if method in {'POST', 'DELETE'} else None)
    for attempt in range(1, 5):
        try:
            with build_opener(NoRedirect()).open(req, timeout=30) as response:
                return response.status, response.headers, response.read()
        except HTTPError as error:
            status = error.code
            error.close()
            if status not in {408, 429, 500, 502, 503, 504} or attempt == 4:
                raise RegistryHTTPError(method, status) from None
            reason = f'HTTP {status}'
        except (URLError, OSError, http.client.HTTPException):
            if attempt == 4:
                raise RuntimeError(f'Cannot reach GHCR during {method} after 4 attempts; '
                                   'check network/proxy settings or retry later.') from None
            reason = 'connection interrupted'
        delay = 2 ** attempt
        # Do not log the URL/query, headers or raw exception: they may contain tokens.
        print(f'GHCR permission check: {reason}; retrying {method} in {delay} seconds '
              f'(attempt {attempt + 1}/4)...', flush=True)
        time.sleep(delay)


def check_push(repository, authorization):
    """Start and cancel an empty blob upload; no image, tag or manifest is published."""
    if not re.fullmatch(r'[a-z0-9_.-]+/rokorag-[a-z0-9_.-]+', repository):
        raise ValueError('Unexpected GHCR release repository.')
    try:
        query = urlencode({'service': 'ghcr.io', 'scope': f'repository:{repository}:pull,push'})
        _, _, body = request('https://ghcr.io/token?' + query, authorization)
        try:
            value = json.loads(body)
            token = value.get('token') or value['access_token']
            if not isinstance(token, str) or not token:
                raise ValueError('Empty token')
        except (ValueError, KeyError, TypeError):
            raise RuntimeError('GHCR returned an invalid authentication response.') from None
        bearer = 'Bearer ' + token
        url = f'https://ghcr.io/v2/{repository}/blobs/uploads/'
        status, headers, _ = request(url, bearer, 'POST')
        if status != 202 or not headers.get('Location'):
            raise RuntimeError('GHCR did not accept the upload permission check.')
        location = urljoin(url, headers['Location'])
        parsed = urlsplit(location)
        if (parsed.scheme != 'https' or parsed.netloc != 'ghcr.io'
                or not parsed.path.startswith((f'/v2/{repository}/blobs/uploads/',
                                               f'/v2/{repository}/blobs/upload/'))):
            raise RuntimeError('GHCR returned an unexpected upload cancellation URL.')
        try:
            status, _, _ = request(location, bearer, 'DELETE')
        except RegistryHTTPError as error:
            if error.status != 405:
                raise
            # GHCR currently accepts uploads but does not implement cancellation.
            # No data was sent; the empty session expires on the registry.
            return
        if status != 204:
            raise RuntimeError('GHCR did not confirm cancellation of the empty upload.')
    except RuntimeError as error:
        raise RuntimeError(f'Upload permission check for ghcr.io/{repository} failed: {error}') from None
