"""Exercise local desktop setup routes and package contents with isolated stores and files."""
import io
import json
from pathlib import Path
from uuid import uuid4
import zipfile
from unittest.mock import Mock, AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.console_auth_fixtures import add_audit_context
from shared.desktop_bundle import ExtensionAssetsError, bundle, chatgpt_bundle, chatgpt_archive_folder, validate_assets
from shared.local_claude import LocalClaudeStore, LocalChatgptStore, fingerprint
from console import local_claude


def test_bundle_contains_only_configured_binary_and_manifest(tmp_path):
    """
    GIVEN the local Claude case configured with identifier.
    WHEN bundle() runs.
    THEN bundle() is truthy and set() equals {'manifest.json',
      'server/rokorag-proxy.exe'}.
    """
    (tmp_path / 'version.txt').write_text('0.5.0')
    for arch in ('amd64', 'arm64'):
        (tmp_path / arch).mkdir()
        (tmp_path / arch / 'rokorag-proxy.exe').write_bytes(b'MZ'+arch.encode())
    identifier = uuid4()
    assert bundle(identifier, 'https://192.168.13.8/mcp', 'amd64', tmp_path)
    for arch in ('amd64', 'arm64'):
        data = bundle(identifier, 'https://rag.example.com/mcp', arch, tmp_path)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert set(archive.namelist()) == {'manifest.json', 'server/rokorag-proxy.exe'}
            manifest = json.loads(archive.read('manifest.json'))
            assert manifest['name'] == 'rokorag-local-' + identifier.hex
            assert manifest['server']['mcp_config']['args'] == ['--url', 'https://rag.example.com/mcp', '--oauth', '--capture', 'off']
            assert archive.read('server/rokorag-proxy.exe') == b'MZ'+arch.encode()
    with pytest.raises(ValueError):
        bundle(identifier, 'http://rag.example.com/mcp', 'amd64', tmp_path)
    with pytest.raises(ValueError):
        bundle(identifier, 'https://rag.example.com/mcp', '../../bad', tmp_path)


def test_extension_assets_require_version_and_both_windows_binaries(tmp_path):
    """
    GIVEN the local Claude fixtures used by this case.
    WHEN validate_assets() runs.
    THEN validate_assets() equals '0.5.0' and ExtensionAssetsError is raised.
    """
    (tmp_path / 'version.txt').write_text('0.5.0')
    for arch in ('amd64', 'arm64'):
        (tmp_path / arch).mkdir()
        (tmp_path / arch / 'rokorag-proxy.exe').write_bytes(b'MZbinary')
    assert validate_assets(tmp_path) == '0.5.0'
    (tmp_path / 'arm64' / 'rokorag-proxy.exe').unlink()
    with pytest.raises(ExtensionAssetsError, match='missing or unreadable'):
        validate_assets(tmp_path)
    (tmp_path / 'arm64' / 'rokorag-proxy.exe').write_bytes(b'wrong')
    with pytest.raises(ExtensionAssetsError, match='Invalid Windows arm64'):
        validate_assets(tmp_path)
    (tmp_path / 'arm64' / 'rokorag-proxy.exe').write_bytes(b'MZbinary')
    (tmp_path / 'version.txt').write_text('latest')
    with pytest.raises(ExtensionAssetsError, match='Invalid desktop extension release version'):
        validate_assets(tmp_path)


def test_chatgpt_plugin_contains_installer_manifest_and_desktop_bridge(tmp_path):
    """
    GIVEN the local Claude case configured with identifier.
    WHEN chatgpt_archive_folder() runs.
    THEN chatgpt_archive_folder() equals folder and set() equals the expected value.
    """
    (tmp_path / 'version.txt').write_text('0.5.0')
    for arch in ('amd64', 'arm64'):
        (tmp_path / arch).mkdir()
        (tmp_path / arch / 'rokorag-proxy.exe').write_bytes(b'MZ' + arch.encode())
    identifier = uuid4()
    for arch, suffix in [('amd64', 'x64'), ('arm64', 'arm64')]:
        folder = f'RokoRAG-ChatGPT-Local-0.5.0-windows-{suffix}'
        assert chatgpt_archive_folder('0.5.0', arch) == folder
        with zipfile.ZipFile(io.BytesIO(chatgpt_bundle(identifier, 'https://rag.example.com/mcp', arch, tmp_path))) as archive:
            plugin = folder + '/RokoRAG-ChatGPT-Local'
            assert set(archive.namelist()) == {plugin + '/plugin.json', plugin + '/mcp.json',
                plugin + '/server/rokorag-proxy.exe', folder + '/install.ps1', folder + '/uninstall.ps1'}
            manifest = json.loads(archive.read(plugin + '/plugin.json'))
            mcp = json.loads(archive.read(plugin + '/mcp.json'))
            assert manifest['name'] == 'rokorag-local-' + identifier.hex
            assert mcp['mcpServers']['rokorag']['type'] == 'stdio'
            command = mcp['mcpServers']['rokorag']['command']
            assert command == './server/rokorag-proxy.exe'
            assert plugin + '/' + command[2:] in archive.namelist()
            assert 'cwd' not in mcp['mcpServers']['rokorag']
            assert mcp['mcpServers']['rokorag']['args'] == ['--url', 'https://rag.example.com/mcp', '--client', 'chatgpt', '--oauth', '--capture', 'off']
            assert archive.read(plugin + '/server/rokorag-proxy.exe') == b'MZ' + arch.encode()


@pytest.mark.parametrize('host', ['127.0.0.1', 'localhost', '127.9.8.7', '[::1]', '0.0.0.0', '[::]'])
def test_local_packages_reject_workstation_only_addresses(tmp_path, host):
    """
    GIVEN local Claude with the supplied host cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    for builder in (bundle, chatgpt_bundle):
        with pytest.raises(ValueError, match='server HTTPS address points to this computer'):
            builder(uuid4(), f'https://{host}/mcp', 'amd64', tmp_path)


@pytest.fixture
def row():
    return dict(attempt=str(uuid4()), installation_id=str(uuid4()), revision=2,
        phase=3, subject=None, events={}, name='My local Claude', complete=False)


def test_evidence_requires_verified_windows_identity_and_current_attempt(row):
    """
    GIVEN the local Claude case configured with store.
    WHEN store.record() runs.
    THEN evidence requires verified Windows identity and current attempt.
    """
    store = LocalClaudeStore.__new__(LocalClaudeStore)
    store.active = Mock(return_value=[row])
    store.query = Mock()
    with patch('shared.local_claude.windows_subject', return_value=None):
        store.record(row['attempt'], 'activity', token='oauth-token')
    store.query.assert_not_called()
    with patch('shared.local_claude.windows_subject', return_value='S-1-5-21-1'):
        store.record(str(uuid4()), 'activity', token='rrw1_token')
        store.query.assert_not_called()
        store.record(row['attempt'], 'activity', token='rrw1_token')
    query, values = store.query.call_args.args
    events = json.loads(values[0])
    assert events['activity']['subject'] == 'S-1-5-21-1'
    assert 'rrw1_token' not in str(values)
    assert 'revision=(SELECT revision' in query
    assert 'events=%s::jsonb' in query


@pytest.mark.parametrize('concurrent_activity', [False, True])
def test_search_tool_counts_before_identity_confirmation(row, concurrent_activity):
    """GIVEN a pending Claude connection, WHEN its first search overlaps activity reporting,
    THEN the wizard can confirm that same identity and retain its successful search.
    """
    from app.api.routes import search as search_api
    from app.schemas.search import SearchRequest
    store = LocalClaudeStore.__new__(LocalClaudeStore)
    store.active = lambda: [row]
    sid = 'S-1-5-21-1'
    def save(sql, values):
        """Model the database compare-and-set and one competing activity write."""
        if concurrent_activity and not row['events']:
            row['events'] = {'activity': {'id': 'competing', 'subject': sid}, 'activity_time': {'at': 'now'}}
            return []
        assert json.loads(values[4]) == row['events']
        row['events'] = {**json.loads(values[0]), values[1]: {'at': 'now'}}
        return [row['attempt']]
    store.query = save
    with patch('shared.local_claude.LocalClaudeStore', return_value=store), \
         patch('shared.local_claude.windows_subject', return_value=sid), \
         patch.object(search_api, '_search', return_value={'results': []}):
        search_api.search(SearchRequest(query='test'), 'Bearer valid', 'direct', '', 'claude')
    assert row['events']['activity']['subject'] == sid
    assert row['events']['search']
    if concurrent_activity:
        assert row['events']['activity']['id'] == 'competing'
    before = dict(row['events'])
    with patch('shared.local_claude.windows_subject', return_value='S-1-5-21-2'):
        store.record(row['attempt'], 'search', token='other')
    assert row['events'] == before


def test_renewed_tokens_keep_evidence_but_other_users_do_not(row):
    """
    GIVEN the local Claude case configured with store and events.
    WHEN fingerprint() runs.
    THEN events['documents'] equals [fingerprint('document')] and store.query receives
      no calls.
    """
    row['subject'] = 'S-1-5-21-1'
    store = LocalClaudeStore.__new__(LocalClaudeStore)
    store.active = Mock(return_value=[row]); store.query = Mock()
    with patch('shared.local_claude.windows_subject', return_value=row['subject']):
        store.record(row['attempt'], 'search', token='rrw1_new', documents=['document'])
    events = json.loads(store.query.call_args.args[1][0])
    assert events['documents'] == [fingerprint('document')]
    store.query.reset_mock()
    with patch('shared.local_claude.windows_subject', return_value='S-1-5-21-2'):
        store.record(row['attempt'], 'search', token='rrw1_other')
    store.query.assert_not_called()


def test_only_documents_from_confirmed_search_count(row):
    """
    GIVEN the local Claude case configured with store.
    WHEN store.record() runs.
    THEN store.query receives no calls and store.query receives the expected call.
    """
    row['subject'] = 'S-1-5-21-1'
    row['events'] = {'documents': [fingerprint('known')]}
    store = LocalClaudeStore.__new__(LocalClaudeStore)
    store.active = Mock(return_value=[row]); store.query = Mock()
    store.record(row['attempt'], 'document', document='other')
    store.query.assert_not_called()
    store.record(row['attempt'], 'document', document='known')
    store.query.assert_called_once()


def test_chatgpt_evidence_uses_separate_table(row):
    """
    GIVEN the local Claude case configured with store.
    WHEN store.record() runs.
    THEN ChatGPT evidence uses separate table.
    """
    store = LocalChatgptStore.__new__(LocalChatgptStore)
    store.active = Mock(return_value=[row]); store.query = Mock()
    with patch('shared.local_claude.windows_subject', return_value='S-1-5-21-1'):
        store.record(row['attempt'], 'activity', token='rrw1_token')
    assert 'ai.local_chatgpt_setup' in store.query.call_args.args[0]


def test_direct_activity_selects_desktop_setup_by_client_label():
    """
    GIVEN the local Claude case configured with app.
    WHEN the client sends POST /api/v1/chat/direct/setup-activity.
    THEN direct activity selects desktop setup by client label.
    """
    from app.api.routes.chat_oauth import router
    app = FastAPI(); app.include_router(router)
    with patch('app.api.routes.search.native_identity', return_value=(Mock(), 'rrw1_token')), \
         patch('shared.local_claude.LocalClaudeStore') as claude_store, \
         patch('shared.local_claude.LocalChatgptStore') as chatgpt_store:
        claude_store.return_value.active.return_value = [{'attempt': uuid4()}]
        chatgpt_store.return_value.active.return_value = [{'attempt': uuid4()}]
        client = TestClient(app)
        response = client.post('/api/v1/chat/direct/setup-activity', json={'operation': 'tools/list'},
                               headers={'X-RokoRAG-Local-Client': 'chatgpt'})
        assert response.status_code == 200
        assert response.json()['attempts'] == [str(chatgpt_store.return_value.active.return_value[0]['attempt'])]
        claude_store.assert_not_called()


def test_direct_mcp_app_installs_label_middleware_on_served_app():
    """
    GIVEN the local Claude fixtures used by this case.
    WHEN any() runs.
    THEN any() is truthy.
    """
    from mcp_service.config import Settings
    from mcp_service.server import create_server
    from mcp_service.local_client import ClientLabelMiddleware
    with patch('mcp_service.auth.NativeTokenVerifier'):
        server = create_server(Settings('http://rokorag', issuer='https://rag.example.com', provider='direct'))
    for _ in range(2):
        app = server.streamable_http_app()
        assert any(m.cls is ClientLabelMiddleware for m in app.user_middleware)


def state(row):
    return dict(row=row, phase=row['phase'], ready=True, valid=True, supported=True,
        direct={'enabled': True, 'revision': 2}, citations=False, events=row['events'],
        endpoint='https://rag.example.com/mcp', server_address='https://rag.example.com', server_host='rag.example.com',
        address_ready=True, address_issue='', access={'title':'Enabled','detail':'Ready'}, checked_at='now')


@pytest.fixture
def client(monkeypatch):
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    app = FastAPI(); add_audit_context(app); app.include_router(local_claude.router)
    return TestClient(app)


@pytest.mark.parametrize('phase', [1,2,3,4])
def test_wizard_renders_steps(client, row, phase):
    """
    GIVEN a Claude Desktop setup at one of the supported phases.
    WHEN the administrator opens the local connection wizard.
    THEN the prepared connection opens at installation or its saved verification
    step with a single current-step indicator and refreshable diagnostics.
    """
    row['phase'] = phase
    with patch.object(local_claude, 'snapshot', return_value=state(row)):
        result = client.get('/admin/chat-clients/local')
    assert result.status_code == 200
    assert 'Connect Claude Desktop' in result.text
    assert result.text.count('aria-current="step"') == 1
    assert f'aria-current="step">{max(phase, 2)}.' in result.text
    assert 'id="local-refresh"' in result.text
    assert 'id="local-copy-diagnostics"' in result.text


def test_chatgpt_wizard_guides_local_plugin_install(client, row):
    """
    GIVEN a local ChatGPT connection ready for installation.
    WHEN the administrator opens its wizard.
    THEN the page provides the Windows plugin download, installation, local Work thread,
      and server trust instructions.
    """
    row['phase'] = 1
    with patch.object(local_claude, 'snapshot', return_value=state(row)):
        result = client.get('/admin/chat-clients/local-chatgpt')
    assert result.status_code == 200
    assert 'Connect ChatGPT Desktop' in result.text
    assert '/admin/chat-clients/local-chatgpt/download/amd64' in result.text
    assert 'install.ps1' in result.text
    assert 'local Work thread' in result.text
    assert 'RokoRAG server address:' in result.text
    assert 'Change server address' in result.text
    assert 'Trusted Root Certification Authorities' in result.text


@pytest.mark.parametrize('path,title', [
    ('/admin/chat-clients/local', 'Claude'),
    ('/admin/chat-clients/local-chatgpt', 'ChatGPT'),
])
def test_local_pages_read_https_status_through_real_client(client, monkeypatch, path, title):
    """
    GIVEN native ingress reporting an active HTTPS address.
    WHEN the administrator opens either local desktop wizard through its real ingress
      client.
    THEN the page shows the provider and public MCP endpoint and closes the ingress
      connection.
    """
    from tests.test_ingress_client import response_socket
    profile = {'active': {'version': 1, 'hostname': 'rag.example.com', 'mode': 'generated'}}
    sock = response_socket(body=json.dumps(profile).encode())
    monkeypatch.setenv('MCP_IDENTITY_MODE', 'native_single_user')
    monkeypatch.setenv('ROKORAG_DIRECT_ORIGIN', 'https://rag.example.com')
    with patch.object(local_claude, 'DirectMcpStore') as direct_store, \
         patch.object(local_claude, 'store_for') as local_store, \
         patch.object(local_claude, 'SourceDocumentSettings') as citation_store, \
         patch.object(local_claude, 'access_status', return_value={'title': 'Disabled', 'detail': 'Enable access'}), \
         patch('shared.ingress_client.socket', Mock(socket=Mock(return_value=sock))):
        direct_store.return_value.get.return_value = {'enabled': False, 'ready': False, 'revision': 1}
        local_store.return_value.get.return_value = None
        citation_store.return_value.get.return_value = {'enabled': False}
        result = client.get(path)
    assert result.status_code == 200
    assert f'Connect {title} Desktop' in result.text
    assert 'https://rag.example.com/mcp' in result.text
    sock.close.assert_called_once()


def test_first_windows_setup_downloads_before_enabling_access(client, monkeypatch, tmp_path):
    """GIVEN an unconfigured Windows gateway on port 9443 without a management socket.
    WHEN the admin opens local setup and downloads either extension before enabling access.
    THEN instructions and both configured packages are available without saving a connection.
    """
    server = 'https://bigboy:9443'
    monkeypatch.setenv('DATABASE_URL', 'postgresql://unused/test')
    for key in ('CONSOLE_PUBLIC_URL', 'ROKORAG_DIRECT_ORIGIN'):
        monkeypatch.setenv(key, server)
    monkeypatch.setenv('MCP_IDENTITY_MODE', 'native_single_user')
    (tmp_path / 'version.txt').write_text('0.5.0')
    with patch.object(local_claude, 'ingress_call', side_effect=FileNotFoundError), \
         patch.object(local_claude.DirectMcpStore, 'get', return_value={'revision': 1, 'enabled': False}), \
         patch.object(LocalClaudeStore, 'get', return_value=None), \
         patch.object(local_claude.SourceDocumentSettings, 'get', return_value={'enabled': False}), \
         patch('shared.desktop_bundle.bundle', side_effect=lambda i, e, a: bundle(i, e, a, tmp_path)):
        for arch in ('amd64', 'arm64'):
            (tmp_path / arch).mkdir()
            (tmp_path / arch / 'rokorag-proxy.exe').write_bytes(b'MZ' + arch.encode())
        page = client.get(local_claude.BASE)
        assert 'Drag .MCPB or .DXT files here to install' in page.text and 'Enable direct HTTPS access' in page.text
        for arch in ('amd64', 'arm64'):
            path = f'{local_claude.BASE}/download/{arch}'
            assert f'href="{path}"' in page.text
            response = client.get(path)
            assert response.status_code == 200
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                manifest = json.loads(archive.read('manifest.json'))
                assert server + '/mcp' in manifest['server']['mcp_config']['args']
                assert archive.read('server/rokorag-proxy.exe') == b'MZ' + arch.encode()


def test_snapshot_uses_active_https_address_and_detects_stale_direct_settings(row):
    """
    GIVEN the local Claude case configured with direct.
    WHEN local_claude.snapshot() runs.
    THEN snapshot uses active HTTPS address and detects stale direct settings.
    """
    from datetime import datetime, timezone
    direct = {'revision': 2, 'enabled': True, 'runtime_revision': 2,
              'runtime_heartbeat': datetime.now(timezone.utc)}
    row['endpoint'] = 'https://rag.example.com/mcp'
    with patch.object(local_claude, 'DirectMcpStore') as direct_store, \
         patch.object(local_claude, 'LocalChatgptStore') as local_store, \
         patch.object(local_claude, 'SourceDocumentSettings') as citation_store, \
         patch.object(local_claude, 'ingress_call', return_value={'active': {'version': 1, 'hostname': 'rag.example.com', 'mode': 'generated'}}), \
         patch.object(local_claude, 'origin', return_value='https://127.0.0.1'), \
         patch.object(local_claude, 'access_status', return_value={'title': 'Enabled', 'detail': 'Ready'}):
        direct_store.return_value.get.return_value = direct
        local_store.return_value.get.return_value = row
        citation_store.return_value.get.return_value = {'enabled': True}
        state = local_claude.snapshot('chatgpt')
    assert state['server_address'] == 'https://rag.example.com'
    assert state['endpoint'] == 'https://rag.example.com/mcp'
    assert not state['address_ready']
    assert not state['valid']
    assert 'do not match' in state['address_issue']


def test_local_download_is_blocked_when_server_address_is_stale(client, row):
    """
    GIVEN a local extension setup with a stale server address.
    WHEN the administrator requests its download.
    THEN the route returns a conflict with repair guidance before packaging the
      extension.
    """
    current = state(row)
    current.update(address_ready=False, address_issue='The server address needs repair.', valid=False)
    with patch.object(local_claude, 'snapshot', return_value=current), \
         patch('shared.desktop_bundle.chatgpt_bundle') as package:
        response = client.get('/admin/chat-clients/local-chatgpt/download/amd64')
    assert response.status_code == 409
    assert 'server address needs repair' in response.text
    package.assert_not_called()


def test_chatgpt_download_uses_versioned_filename(client, row):
    """
    GIVEN a ready ChatGPT Desktop installation with a versioned plugin bundle.
    WHEN the administrator downloads the Windows x64 archive.
    THEN the download uses the version and architecture in its filename.
    """
    with patch.object(local_claude, 'snapshot', return_value=state(row)), \
         patch('shared.desktop_bundle.chatgpt_bundle', return_value=b'zip'), \
         patch('shared.desktop_bundle.validate_assets', return_value='0.5.0'):
        response = client.get('/admin/chat-clients/local-chatgpt/download/amd64')
    assert response.status_code == 200
    assert 'RokoRAG-ChatGPT-Local-0.5.0-windows-x64.zip' in response.headers['content-disposition']


@pytest.mark.parametrize('ready', [False, True])
@pytest.mark.parametrize('phase', [1, 2])
def test_download_visible_after_access_enabled_without_second_name_field(client, row, phase, ready):
    """
    GIVEN a named Claude Desktop connection with direct access enabled.
    WHEN the administrator opens the extension step across the supplied phases.
    THEN the page keeps the current name and exposes both Windows downloads without a
      duplicate name input.
    """
    row['phase'] = phase
    current = state(row); current['ready'] = ready
    with patch.object(local_claude, 'snapshot', return_value=current):
        result = client.get('/admin/chat-clients/local')
    assert 'Connection: <strong' in result.text
    assert row['name'] in result.text
    assert '<input type="text" name="name"' not in result.text
    assert 'Connection name</label>' not in result.text
    assert 'Download Windows x64 extension' in result.text
    assert 'Download Windows ARM64 extension' in result.text
    assert 'Continue to extension download' not in result.text


def test_download_allowed_while_native_is_applying(client, row):
    """
    GIVEN enabled direct access with native configuration still applying.
    WHEN the administrator downloads the Claude Desktop extension.
    THEN the route serves the bundle while native preparation continues.
    """
    row['phase'] = 1
    current = state(row); current['ready'] = False
    with patch.object(local_claude, 'snapshot', return_value=current), patch('shared.desktop_bundle.bundle', return_value=b'bundle'):
        response = client.get('/admin/chat-clients/local/download/amd64')
    assert response.status_code == 200
    assert response.content == b'bundle'


def test_disabled_https_shows_enable_action_without_downloads(client, row):
    """
    GIVEN a local connection whose direct HTTPS access is disabled.
    WHEN the administrator opens the wizard and requests a download directly.
    THEN the wizard offers the enable action and the download route responds with a
      conflict.
    """
    current = state(row)
    current['valid'] = False
    current['phase'] = 1
    current['direct']['enabled'] = False
    with patch.object(local_claude, 'snapshot', return_value=current):
        result = client.get('/admin/chat-clients/local')
        download = client.get('/admin/chat-clients/local/download/amd64')
    assert 'Enable direct HTTPS access' in result.text
    assert 'aria-current="step">1.' in result.text
    assert 'Download Windows x64 extension' not in result.text
    assert download.status_code == 409
    assert 'Enable direct HTTPS access' in download.text


def test_changed_setup_and_missing_assets_have_distinct_download_errors(client, row):
    """
    GIVEN a stale setup and, separately, a ready setup with missing Windows assets.
    WHEN the administrator requests each extension download.
    THEN the route distinguishes a setup conflict from missing server assets.
    """
    current = state(row)
    current['valid'] = False
    with patch.object(local_claude, 'snapshot', return_value=current):
        stale = client.get('/admin/chat-clients/local/download/amd64')
    assert stale.status_code == 409
    assert 'HTTPS address or local setup changed' in stale.text
    current['valid'] = True
    with patch.object(local_claude, 'snapshot', return_value=current), \
            patch('shared.desktop_bundle.bundle', side_effect=ExtensionAssetsError('missing')):
        missing = client.get('/admin/chat-clients/local/download/amd64')
    assert missing.status_code == 503
    assert 'Console image is missing or has invalid Windows extension files' in missing.text
    assert 'missing</p>' not in missing.text


@pytest.mark.parametrize('arch', ['amd64', 'arm64'])
def test_download_packages_both_architectures(client, row, arch, tmp_path):
    """
    GIVEN separate Windows proxy binaries for x64 and ARM64.
    WHEN the administrator downloads the extension for each architecture.
    THEN each archive contains the binary that matches the requested architecture.
    """
    (tmp_path / 'version.txt').write_text('0.5.0')
    for name in ('amd64', 'arm64'):
        (tmp_path / name).mkdir()
        (tmp_path / name / 'rokorag-proxy.exe').write_bytes(b'MZ' + name.encode())
    current = state(row)
    current['ready'] = False
    with patch.object(local_claude, 'snapshot', return_value=current), \
            patch('shared.desktop_bundle.bundle', side_effect=lambda installation, endpoint, architecture:
                  bundle(installation, endpoint, architecture, tmp_path)):
        response = client.get(f'/admin/chat-clients/local/download/{arch}')
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.read('server/rokorag-proxy.exe') == b'MZ' + arch.encode()


@pytest.mark.parametrize('phase', [3, 4])
def test_extension_download_stays_visible_during_later_steps(client, row, phase):
    """
    GIVEN a local setup that has moved beyond the install step.
    WHEN the administrator reopens its wizard.
    THEN the extension remains available to install or update.
    """
    row['phase'] = phase
    with patch.object(local_claude, 'snapshot', return_value=state(row)):
        result = client.get('/admin/chat-clients/local')
    assert 'Install or update the extension' in result.text
    assert 'Download Windows x64 extension' in result.text


def test_cannot_confirm_stale_or_unobserved_request(client, row):
    """
    GIVEN a request that the active setup has not observed.
    WHEN the administrator attempts to confirm it.
    THEN the setup stays at the current step and the response asks for successful
      activity.
    """
    with patch.object(local_claude, 'snapshot', return_value=state(row)), patch.object(local_claude, 'LocalClaudeStore') as store:
        result = client.post('/admin/chat-clients/local', data={'action':'confirm','attempt':row['attempt'], 'confirm':'on'})
    assert 'Wait for a successful' in result.text
    store.return_value.transition.assert_not_called()


def test_confirm_binds_native_subject(client, row):
    """
    GIVEN a successful native sign-in for the current setup attempt.
    WHEN the administrator confirms the observed request.
    THEN the wizard advances with the Windows subject from the native event.
    """
    row['events'] = {'activity': {'id':'event','subject':'S-1-5-21-1'}}
    with patch.object(local_claude, 'snapshot', return_value=state(row)), patch.object(local_claude, 'LocalClaudeStore') as store:
        result = client.post('/admin/chat-clients/local', data={'action':'confirm','attempt':row['attempt'], 'activity':'event','confirm':'on'}, follow_redirects=False)
    assert result.status_code == 303
    store.return_value.transition.assert_called_once_with(row, 4, subject='S-1-5-21-1')


def test_connection_test_checks_personal_login_configuration(client, row):
    """
    GIVEN a local installation ready to test and personal sign-in initially unavailable.
    WHEN the administrator starts a test before and after sign-in is configured.
    THEN the wizard initially explains the issue and keeps the download available, then
      advances once sign-in is ready.
    """
    row['phase'] = 1
    current = state(row)
    current['server_address'] = 'https://rag.example.com'
    with patch.object(local_claude, 'snapshot', return_value=current), patch.object(local_claude, 'LocalClaudeStore') as store, \
            patch('console.personal_login.authorization_service') as login:
        login.side_effect = local_claude.OidcAuthError('unavailable')
        form = {'action':'verify', 'attempt':row['attempt']}
        error_page = client.post('/admin/chat-clients/local', data=form).text
        assert 'Local sign-in setup is unavailable' in error_page
        assert 'Download Windows x64 extension' in error_page
        store.return_value.transition.assert_not_called()
        login.side_effect = None
        assert client.post('/admin/chat-clients/local', data=form, follow_redirects=False).status_code == 303
        store.return_value.transition.assert_called_once_with(row, 3)


def test_finish_requires_search_and_optional_document(client, row):
    """
    GIVEN a local setup awaiting evidence from its activity test.
    WHEN the administrator attempts to finish before and after the required events
      arrive.
    THEN completion requires a search and, if citations are enabled, confirmed document
      delivery.
    """
    row['phase'] = 4
    current = state(row)
    with patch.object(local_claude, 'snapshot', return_value=current), patch.object(local_claude, 'LocalClaudeStore') as store:
        body = {'action':'complete','attempt':row['attempt']}
        client.post('/admin/chat-clients/local', data=body)
        store.return_value.transition.assert_not_called()
        row['events']['search'] = {'at':'now'}
        assert client.post('/admin/chat-clients/local', data=body, follow_redirects=False).status_code == 303
        store.reset_mock(); current['citations'] = True
        client.post('/admin/chat-clients/local', data=body)
        store.return_value.transition.assert_not_called()
        assert 'name="confirm" disabled' not in client.get('/admin/chat-clients/local').text
        assert client.post('/admin/chat-clients/local', data={**body, 'confirm':'on'}, follow_redirects=False).status_code == 303
        row['events']['document'] = {'at':'now'}
        assert client.post('/admin/chat-clients/local', data={**body, 'confirm':'on'}, follow_redirects=False).status_code == 303
