# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Native prerequisite inspection and the protocol 3 Linux installation entry point."""
from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from http.client import HTTPSConnection
from urllib.parse import urlparse
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

if __package__ in {None, ''}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.deployment import docker_operations as swarm
from deployment.native_identity import NativeIdentity, discover_identity, local_management_port, storage_access_token, registration_operation


@dataclass(frozen=True)
class Installation:
    layout: str
    role: str
    native_runtime: str = 'development-process'

    def __post_init__(self) -> None:
        if self.layout not in {'one-machine', 'two-machine'}:
            raise ValueError('Choose one-machine or two-machine.')
        if self.role not in {'both', 'native', 'docker'}:
            raise ValueError('Choose native or docker for a two-machine installation.')
        if (self.layout == 'one-machine') != (self.role == 'both'):
            raise ValueError('One-machine uses both roles; two-machine requires a local native or docker role.')
        if self.native_runtime not in {'development-process', 'windows-service'}:
            raise ValueError('Choose development-process or windows-service for the native runtime.')

    @property
    def needs_native(self) -> bool:
        return self.role in {'native', 'both'}

    @property
    def needs_docker(self) -> bool:
        return self.role in {'docker', 'both'}


def discover_native() -> dict:
    if os.name != 'nt':
        return {}
    # Do not inspect CommandLine: an older launch command could contain secrets.
    script = r'''$service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
$process = if ($service) {
    if ($service.ProcessId -gt 0) {
        Get-CimInstance Win32_Process -Filter "ProcessId=$($service.ProcessId)"
    }
} else {
    Get-CimInstance Win32_Process -Filter "Name='RokoRAG.Agent.Host.exe'" | Select-Object -First 1
}
$processAccount = $null
if ($process) {
    $owner = Invoke-CimMethod -InputObject $process -MethodName GetOwner -ErrorAction SilentlyContinue
    if ($owner.ReturnValue -eq 0 -and $owner.User) {
        $processAccount = if ($owner.Domain) { "$($owner.Domain)\$($owner.User)" } else { $owner.User }
    }
}
$serviceExecutable = $null
if ($service.PathName -match '^\s*"([^"]+)"') { $serviceExecutable = $Matches[1] }
elseif ($service.PathName -match '^(.*?\.exe)(?:\s|$)') { $serviceExecutable = $Matches[1] }
@{service_installed=($null -ne $service); service_state=$service.State;
service_account=$service.StartName; process_account=$processAccount; executable=$process.ExecutablePath;
service_executable=$serviceExecutable} | ConvertTo-Json -Compress'''
    result = subprocess.run(['powershell','-NoProfile','-NonInteractive','-Command',script],
                            capture_output=True,text=True,timeout=20)
    if result.returncode:
        raise ValueError('Could not inspect the local Native Agent. Supply --native-app and check Windows service-query permissions.')
    return json.loads(result.stdout)


def find_native_app(explicit: Path | None = None) -> Path | None:
    if explicit is not None:
        return explicit.resolve() if explicit.is_file() else None
    from scripts.deployment.release_artifacts import is_release, native_path
    if is_release(swarm.ROOT):
        return native_path(swarm.ROOT)
    found = discover_native()
    for candidate in (found.get('service_executable'), found.get('executable'), shutil.which('RokoRAG.Agent.Host.exe')):
        if candidate and Path(candidate).is_file():
            return Path(candidate).resolve()
    return None


def writable_directory(directory: Path) -> None:
    # Probe an existing directory; preflight does not create an installation tree.
    if not directory.is_dir():
        raise ValueError(f'Configuration directory does not exist: {directory}')
    with tempfile.TemporaryFile(dir=directory) as probe:
        probe.write(b'ROKORAG permission probe')
        probe.flush()


class _PinnedHTTPSConnection(HTTPSConnection):
    def __init__(self, *args, identity: NativeIdentity, **kwargs):
        self.identity = identity
        super().__init__(*args, **kwargs)

    def connect(self):
        super().connect()
        actual = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(actual, self.identity.fingerprint):
            self.close()
            raise ssl.SSLCertVerificationError('Native Agent certificate does not match its verified local identity.')


class _PinnedHTTPSHandler(HTTPSHandler):
    def __init__(self, identity: NativeIdentity, context: ssl.SSLContext):
        super().__init__(context=context)
        self.identity = identity

    def https_open(self, request):
        return self.do_open(_PinnedHTTPSConnection, request, context=self._context, identity=self.identity)


def _read_native_management(endpoint: str, path: str, purpose: str,
                            identity: NativeIdentity | None = None, limit: int = 1024,
                            *, method: str = 'GET', access_token: str | None = None, timeout: int = 5) -> bytes:
    """Read bounded local management metadata with verified TLS and no redirects."""
    local_management_port(endpoint)
    if identity is None:
        raise ValueError('A verified local Native Agent identity is required before querying its management API.')

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cadata=identity.certificate_pem)
    opener = build_opener(ProxyHandler({}), _PinnedHTTPSHandler(identity, context), NoRedirect())
    request = Request(endpoint.rstrip('/') + path, method=method)
    if access_token:
        request.add_header('Authorization', 'Bearer ' + access_token)
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(limit + 1)
            if response.status != 200 or len(body) > limit:
                raise ValueError(f'Native Service returned an unexpected {purpose} response; check its release and logs.')
            return body
    except HTTPError as error:
        if error.code == 404:
            raise ValueError(f'Native Service does not expose the {purpose} API. Update/restart it with a release supporting {path}.') from None
        if error.code == 503:
            raise ValueError('Native Service is available but unhealthy. Check its logs and state-repository access.') from None
        raise ValueError(f'Native Service {purpose} request failed (HTTP {error.code}). Check its configuration and logs.') from None
    except URLError as error:
        if isinstance(error.reason, ssl.SSLCertVerificationError):
            raise ValueError('Native Service certificate is not trusted: it does not match the verified local identity, host, or validity period. Check the Agent instance and restart it if needed.') from None
        if isinstance(error.reason, TimeoutError):
            raise ValueError(f'Native Service {purpose} request timed out after {timeout} seconds. Check its status and logs.') from None
        raise ValueError(f'Cannot reach the Native Service {purpose} API. Start the service and check --native-management-url and its HTTPS configuration.') from None
    except TimeoutError:
        raise ValueError(f'Native Service {purpose} request timed out after {timeout} seconds. Check its status and logs.') from None


def check_native_storage(endpoint: str, identity: NativeIdentity, executable: Path, runtime: str) -> str:
    token = storage_access_token(endpoint, executable, runtime)
    base = '/management/api/v1/storage-sources'
    try:
        sources = json.loads(_read_native_management(endpoint, base, 'storage sources', identity,
                                                    limit=1024 * 1024, access_token=token))
        if not isinstance(sources, list):
            raise ValueError('Native Agent returned invalid storage source metadata.')
        ids = [str(UUID(source['sourceId'])) for source in sources]
        revisions = [source['revision'] for source in sources]
        if len(set(ids)) != len(ids) or any(type(revision) is not int or revision < 1 for revision in revisions):
            raise ValueError('Native Agent returned invalid storage source revisions or duplicate IDs.')
        if not sources:
            return ('Native storage API: available. No sources configured; '
                    'add sources in the RokoRAG console after installation.')
        return (f'Native storage API: available. {len(sources)} source(s) configured; '
                'manage sources and check access in the RokoRAG console.')
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
        raise ValueError('Native Agent returned invalid storage source metadata.') from None



def check_native_health(endpoint: str, identity: NativeIdentity | None = None) -> None:
    if _read_native_management(endpoint, '/management/health/ready', 'readiness', identity).strip() != b'Healthy':
        raise ValueError('Native Service returned an unexpected readiness response; check its release and logs.')


def check_native_capabilities(endpoint: str, identity: NativeIdentity | None = None) -> str:
    body = _read_native_management(endpoint, '/management/deployment/capabilities',
                                   'deployment capabilities', identity, limit=16384)
    try:
        metadata = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise ValueError('Native Service returned invalid deployment capability metadata. Update/restart the Native Agent.') from None
    if (not isinstance(metadata, dict) or metadata.get('agent') != 'rokorag-native-agent'
            or type(metadata.get('protocol_version')) is not int
            or not isinstance(metadata.get('release'), str)
            or not metadata['release'] or len(metadata['release']) > 200
            or not all(character.isascii() and (character.isalnum() or character in '.+-_')
                       for character in metadata['release'])
            or not isinstance(metadata.get('capabilities'), list)
            or not all(isinstance(item, str) for item in metadata['capabilities'])):
        raise ValueError('Native Service returned invalid deployment capability metadata. Update/restart the Native Agent.')
    release = metadata['release']
    from scripts.deployment.native_compatibility import check_metadata
    check_metadata(swarm.ROOT, metadata)
    if metadata['protocol_version'] != 3:
        raise ValueError(f'Native Agent {release}: incompatible deployment protocol '
                         f'{metadata["protocol_version"]} (required: 3). Install a compatible Native Agent release.')
    if 'pairing-v3' not in metadata['capabilities']:
        raise ValueError(f'Native Agent {release}: deployment protocol 3 verified; pairing-v3 is unavailable. '
                         'Install a Native Agent release implementing administrator-authorized registration.')
    return f'Native Agent {release}: deployment protocol 3 and pairing-v3 supported.'


def native_supports_credential_authorization(endpoint: str, identity: NativeIdentity) -> bool:
    body = _read_native_management(endpoint, '/management/deployment/capabilities',
                                   'deployment capabilities', identity, limit=16384)
    try:
        metadata = json.loads(body)
        return (isinstance(metadata, dict) and metadata.get('protocol_version') == 3
                and isinstance(metadata.get('capabilities'), list)
                and 'credential-authorization-v1' in metadata['capabilities'])
    except (ValueError, UnicodeDecodeError):
        return False


def register_native_uri_handler(executable: Path) -> None:
    """Register the interactive credential prompt for the current Windows user."""
    if os.name != 'nt':
        raise ValueError('Native credential-dialog registration requires Windows.')
    import winreg
    command = f'"{executable.resolve()}" --credential-authorization-uri "%1"'
    base = r'Software\Classes\rokorag-native'
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base) as key:
            winreg.SetValueEx(key, None, 0, winreg.REG_SZ, 'URL:RokoRAG Native Agent')
            winreg.SetValueEx(key, 'URL Protocol', 0, winreg.REG_SZ, '')
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r'\DefaultIcon') as key:
            winreg.SetValueEx(key, None, 0, winreg.REG_SZ, f'"{executable.resolve()}",0')
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r'\shell\open\command') as key:
            winreg.SetValueEx(key, None, 0, winreg.REG_SZ, command)
    except OSError:
        raise ValueError('Could not register the Native Agent credential dialog for the current Windows user.') from None


def preflight(installation: Installation, config_path: Path, native_app: Path | None,
              native_management_url: str = 'https://localhost:7443') -> list[str]:
    blockers = []
    number = 0

    def report(message: str, *, blocked: bool = False) -> None:
        nonlocal number
        number += 1
        if blocked:
            blockers.append(message)
        print(f'{number}. {"BLOCKED: " if blocked else ""}{message}', flush=True)

    print('Checking prerequisites\n', flush=True)
    report(f'Local installation account: {getpass.getuser()}')
    try:
        writable_directory(config_path.parent)
        report('Configuration directory: create/write access verified.')
    except (OSError, ValueError):
        report(f'Grant the current account create/write access to {config_path.parent}.', blocked=True)
    if installation.needs_native:
        if os.name != 'nt':
            report('The current Native Agent requires Windows; run the native side on Windows.', blocked=True)
        else:
            discovered = discover_native()
            executable = native_app or (Path(discovered['executable']) if discovered.get('executable') else None)
            if not executable or not executable.is_file():
                report('Native Agent was not found. Install/build it and supply --native-app PATH.', blocked=True)
            else:
                report(f'Native Service executable: {executable}')
            identity = None
            try:
                if executable is None:
                    raise ValueError('Locate the Native Agent executable before verifying its local identity.')
                identity = discover_identity(native_management_url, executable, installation.native_runtime)
                check_native_health(native_management_url, identity)
                report('Native Service API: available and healthy (state repository ready).')
            except (OSError, ValueError) as error:
                report(str(error), blocked=True)
            runtime_label = 'Windows service' if installation.native_runtime == 'windows-service' else 'development process'
            runtime_account = (discovered.get('process_account') or
                               (discovered.get('service_account') if installation.native_runtime == 'windows-service' else None) or
                               'unknown (process owner unavailable)')
            report(f'Native runtime: {runtime_label} (file access inherited from account: {runtime_account}).')
            try:
                if identity is None:
                    raise ValueError('Native deployment capabilities cannot be checked until the local Agent identity is verified.')
                report(check_native_capabilities(native_management_url, identity))
            except (OSError, ValueError) as error:
                report(str(error), blocked=True)
            if installation.native_runtime == 'development-process':
                try:
                    if identity is None or executable is None:
                        raise ValueError('Native storage API cannot be checked until the local Agent identity is verified.')
                    report(check_native_storage(native_management_url, identity, executable, installation.native_runtime))
                except (OSError, ValueError) as error:
                    report(str(error), blocked=True)
            else:
                report('Native source access will use the Windows service account and will be checked when each source is configured.')
    if installation.needs_docker:
        try:
            config = swarm.read_settings(config_path)
            docker = swarm.Docker(config)
            info = json.loads(docker.run('info','--format','{{json .}}'))
            if config.get('wsl_distribution'):
                owner = f'runtime account {config["wsl_runtime_sid"]}' if config.get('wsl_runtime_sid') else 'current account'
                report(f'Docker engine: {owner} has access via WSL {config["wsl_distribution"]}.')
            else:
                report(f'Docker engine: current account has access via context {config["docker_context"]}.')
            status = info.get('Swarm',{})
            if not status.get('ControlAvailable'):
                report('The selected engine is not an unlocked Swarm manager. Initialize/unlock it before deployment.', blocked=True)
            else:
                report('Swarm manager: verified on the selected Docker engine.')
            if info.get('OSType') != 'linux':
                report('Switch Docker to Linux containers for this stack.', blocked=True)
            else:
                report('Container platform: Linux.')
        except (OSError, ValueError, swarm.DeploymentError):
            report('Cannot reach the saved Docker engine. Run uv run python scripts/deploy.py engine to select its connection. Swarm status and container platform could not be determined.', blocked=True)
        report('Native enrollment completes before application images and database work. Runtime services receive scoped role credentials; controller keys stay on the Linux host.')
    return blockers


def execute(request) -> int:
    """Run the installation workflow from a parsed request."""
    from scripts.deployment.install_workflow import InstallWorkflow
    from scripts.deployment.workflow import WorkflowError
    print('RokoRAG Deploy\n', flush=True)
    print(f'Deployment settings: {request.config.resolve()}\n', flush=True)
    try:
        return InstallWorkflow(request, sys.modules[__name__]).run()
    except (WorkflowError, ValueError) as error:
        print(f'Installation check failed: {error}', file=sys.stderr)
        return 1
