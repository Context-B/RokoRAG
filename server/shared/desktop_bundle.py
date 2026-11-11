"""Package release-built binaries; never compile or fetch executables at runtime."""
import io
import ipaddress
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
import zipfile
from uuid import UUID
from shared.source_documents import https_origin

ASSETS = Path(__file__).resolve().parents[1] / 'console' / 'desktop_assets'


class ExtensionAssetsError(Exception):
    """The Console image cannot package its release-built desktop bridge."""


def workstation_address(value):
    """A desktop on another machine cannot use a loopback/listen address."""
    host = urlsplit(https_origin(value)).hostname
    if host == 'localhost' or host.endswith('.localhost'):
        return False
    try:
        address = ipaddress.ip_address(host)
        return not (address.is_loopback or address.is_unspecified)
    except ValueError:
        return True


def require_workstation_endpoint(endpoint):
    if not endpoint.endswith('/mcp') or https_origin(endpoint[:-4]) + '/mcp' != endpoint:
        raise ValueError('Configure the server HTTPS endpoint first.')
    if not workstation_address(endpoint[:-4]):
        raise ValueError('The server HTTPS address points to this computer. Use a server hostname or IP reachable from the Windows workstation.')


def chatgpt_archive_folder(version, architecture):
    if architecture not in {'amd64', 'arm64'} or not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError('Invalid desktop plugin version or architecture.')
    return f'RokoRAG-ChatGPT-Local-{version}-windows-{"x64" if architecture == "amd64" else "arm64"}'


def validate_assets(assets=ASSETS):
    try:
        version = (assets / 'version.txt').read_text().strip()
        if not re.fullmatch(r'\d+\.\d+\.\d+', version):
            raise ExtensionAssetsError('Invalid desktop extension release version.')
        for arch in ('amd64', 'arm64'):
            binary = assets / arch / 'rokorag-proxy.exe'
            with binary.open('rb') as executable:
                if executable.read(2) != b'MZ':
                    raise ExtensionAssetsError(f'Invalid Windows {arch} extension binary.')
    except OSError as exc:
        raise ExtensionAssetsError('Desktop extension assets are missing or unreadable.') from exc
    return version


def bundle(installation_id, endpoint, architecture, assets=ASSETS):
    if architecture not in {'amd64', 'arm64'}:
        raise ValueError('Choose Windows x64 or ARM64.')
    require_workstation_endpoint(endpoint)
    version = validate_assets(assets)
    metadata = dict(manifest_version='0.3', name='rokorag-local-' + UUID(str(installation_id)).hex,
        display_name='RokoRAG Local', version=version,
        description='Connect Claude Desktop to RokoRAG using Personal sign-in.',
        author={'name': 'Context B LLC'}, license='GPL-3.0-only', tools_generated=True,
        compatibility={'platforms': ['win32']},
        server={'type': 'binary', 'entry_point': 'server/rokorag-proxy.exe', 'mcp_config': {
            'command': '${__dirname}/server/rokorag-proxy.exe',
            'args': ['--url', endpoint, '--oauth', '--capture', 'off']}})
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('manifest.json', json.dumps(metadata))
        archive.writestr('server/rokorag-proxy.exe', (assets / architecture / 'rokorag-proxy.exe').read_bytes())
    return output.getvalue()


def chatgpt_bundle(installation_id, endpoint, architecture, assets=ASSETS):
    if architecture not in {'amd64', 'arm64'}:
        raise ValueError('Choose Windows x64 or ARM64.')
    require_workstation_endpoint(endpoint)
    version = validate_assets(assets)
    folder = chatgpt_archive_folder(version, architecture)
    plugin = folder + '/RokoRAG-ChatGPT-Local'
    name = 'rokorag-local-' + UUID(str(installation_id)).hex
    manifest = {
        '$schema': 'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json',
        'name': name, 'version': version,
        'description': 'Connect ChatGPT Desktop to RokoRAG using browser sign-in to RokoRAG.',
        'author': {'name': 'Context B LLC'}, 'license': 'GPL-3.0-only',
        'extensions': {'com.openai': {'interface': {
            'displayName': 'RokoRAG Local', 'shortDescription': 'Search your RokoRAG documents',
            'developerName': 'Context B LLC', 'category': 'Productivity',
            'capabilities': ['Read']}}},
    }
    mcp = {'$schema': 'https://agent-plugins.org/schemas/1.0.0/mcp.schema.json',
           'mcpServers': {'rokorag': {'type': 'stdio',
               'command': './server/rokorag-proxy.exe',
               'args': ['--url', endpoint, '--client', 'chatgpt', '--oauth', '--capture', 'off']}}}
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(plugin + '/plugin.json', json.dumps(manifest, indent=2))
        archive.writestr(plugin + '/mcp.json', json.dumps(mcp, indent=2))
        archive.writestr(plugin + '/server/rokorag-proxy.exe', (assets / architecture / 'rokorag-proxy.exe').read_bytes())
        for action in ('install', 'uninstall'):
            archive.write(Path(__file__).with_name(f'chatgpt_plugin_{action}.ps1'), f'{folder}/{action}.ps1')
    return output.getvalue()
