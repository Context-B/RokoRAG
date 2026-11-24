"""Databasus retirement: no backup controls or backend calls remain active."""
from types import SimpleNamespace
from console.services.oidc_auth_service import Principal
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from console.main import app
from scripts.deployment import docker_operations
from tests.test_swarm_deploy import configuration
from tests.test_ingress import profile


def test_exports_replace_retired_ui_without_calling_databasus():
    """
    GIVEN the backup navigation case configured with bootstrap and auth.
    WHEN client.post() runs.
    THEN page.status_code equals 200 and 'Backup exports' appears in page.text.
    """
    bootstrap = Mock()
    bootstrap.get_state.return_value = SimpleNamespace(setup_required=False)
    auth = Mock()
    auth.authenticate.return_value = Principal('test-user', 'test', None, frozenset({'rokorag-pipeline-admin'}), 'https://identity.test', '12345678-1234-1234-1234-123456789abc')
    auth.csrf_is_valid.return_value = True
    with patch('console.main.identity_bootstrap_service', return_value=bootstrap), \
         patch('console.main.oidc_auth_service', return_value=auth), \
         patch('shared.backup_client.call') as call, \
         patch('console.backups.call', return_value={'protected': False, 'policy': {}, 'history': []}), TestClient(app) as client:
        page = client.get('/services/backups')
        assert page.status_code == 200
        assert 'Backup exports' in page.text
        assert 'Restore a backup' in page.text
        assert '<code>sudo ./restore.sh</code>' in page.text
        assert '<code>sudo /opt/rokorag/restore.sh</code>' in page.text
        assert 'restart the Windows Native Agent service' in page.text
        assert 'https://github.com/Context-B/RokoRAG/blob/main/docs/operate/restore-backup.md' in page.text
        assert 'New backups include their matching encrypted TDE keyring.' in page.text
        assert 'Production restore and recovery-kit tooling are pending.' not in page.text
        assert client.get('/services/backups/status').json()['protected'] is False
        assert client.post('/services/backups').status_code == 403
        for path in ('/services/backups/key', '/services/backups/key/verify'):
            assert client.post(path).status_code == 503
        assert client.get('/internal/backups-auth').status_code == 503
        call.assert_not_called()


def test_no_databasus_service_listener_or_control_mount():
    """
    GIVEN the backup navigation fixtures used by this case.
    WHEN docker_operations.render() runs.
    THEN 'databasus' is absent from stack['services'] and 'databasus_data' is absent
      from stack['volumes'].
    """
    config = configuration()
    config['ingress'] = profile()
    stack, _, _ = docker_operations.render(config)
    assert 'databasus' not in stack['services']
    assert 'databasus_data' not in stack['volumes']
    assert not any('backups-ui' in command for command in stack['services']['traefik']['command'])
    console = stack['services']['console']
    assert console['environment']['ROKORAG_BACKUPS_BROWSER_ENABLED'] == 'false'
    assert not any(m['target'] == '/run/rokorag-backups' for m in console['volumes'])
    assert any(m['target'] == '/run/rokorag-exports' for m in console['volumes'])


def test_export_mutations_require_administrator_and_csrf():
    """
    GIVEN the backup navigation case configured with bootstrap and auth.
    WHEN the client sends POST /services/backups.
    THEN status_code equals 403 and client.get('/services/backups/status').status_code
      equals 403.
    """
    bootstrap = Mock()
    bootstrap.get_state.return_value = SimpleNamespace(setup_required=False)
    auth = Mock()
    auth.authenticate.return_value = Principal('test-user', 'test', None, frozenset({'rokorag-pipeline-admin'}), 'https://identity.test', '12345678-1234-1234-1234-123456789abc')
    auth.csrf_is_valid.return_value = False
    with patch('console.main.identity_bootstrap_service', return_value=bootstrap), \
         patch('console.main.oidc_auth_service', return_value=auth), \
         patch('console.backups.call') as call, TestClient(app) as client:
        assert client.post('/services/backups', data={'action': 'backup'}).status_code == 403
        auth.authenticate.return_value = Principal('test-user', 'test', None, frozenset(), 'https://identity.test', '12345678-1234-1234-1234-123456789abc')
        assert client.get('/services/backups/status').status_code == 403
        call.assert_not_called()
