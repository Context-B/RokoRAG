from copy import deepcopy
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.console_auth_fixtures import add_audit_context

from console import local_claude
from shared.local_claude import LocalClaudeStore, LocalChatgptStore


def integration(client):
    return dict(id=uuid4().hex, generation=uuid4().hex, name=client, enabled=True,
                redirectUris=[f'http://127.0.0.1:1/rokorag/{client}/callback'],
                allowVariableLoopbackPort=True, entraClientId='')


@pytest.mark.parametrize('store_type,selected,other', [
    (LocalClaudeStore, 'claude', 'chatgpt'), (LocalChatgptStore, 'chatgpt', 'claude')])
@pytest.mark.parametrize('action', ['remove', 'revoke', 'disable', 'enable'])
def test_management_changes_only_selected_integration(store_type, selected, other, action):
    """
    GIVEN local connection management with the supplied store type, selected, other,
      action cases.
    WHEN integration() runs.
    THEN connect.return_value.__exit__.call_args.args[0] is None and next() equals
      second.
    """
    first, second = integration(selected), integration(other)
    identifier = str(uuid4())
    database = MagicMock()
    database.execute.side_effect = [Mock(fetchone=lambda: dict(revision=7, clients=deepcopy([first, second]))),
                                   Mock(fetchone=lambda: dict(installation_id=identifier))] + [Mock()] * 4
    with patch('shared.local_claude.psycopg.connect') as connect:
        connect.return_value.__enter__.return_value = database
        store_type('postgresql://test').manage(action, identifier, 7)
        assert connect.return_value.__exit__.call_args.args[0] is None
    calls = database.execute.call_args_list
    clients = json.loads(calls[2].args[1][0])
    assert next(c for c in clients if c['id'] == second['id']) == second
    own = next((c for c in clients if c['id'] == first['id']), None)
    if action == 'remove':
        assert own is None
        assert calls[-1].args[0] == f'DELETE FROM {store_type.table} WHERE singleton'
    else:
        assert own['generation'] != first['generation']
        assert own['enabled'] == (action != 'disable')
    assert 'enabled=' not in calls[2].args[0]  # Shared HTTPS remains enabled.
    for call in calls[3:5]:
        assert call.args[1] == (8, 7)  # Preserve the peer setup evidence at the new revision.


@pytest.mark.parametrize('stale_id,revision', [(True, 7), (False, 6)])
def test_stale_page_cannot_remove_recreated_connection(stale_id, revision):
    """
    GIVEN local connection management with the supplied stale ID, revision cases.
    WHEN pytest.raises() runs.
    THEN stale page cannot remove recreated connection.
    """
    identifier = str(uuid4())
    database = MagicMock()
    database.execute.side_effect = [Mock(fetchone=lambda: dict(revision=7)),
                                   Mock(fetchone=lambda: dict(installation_id=identifier))]
    with patch('shared.local_claude.psycopg.connect') as connect:
        connect.return_value.__enter__.return_value = database
        with pytest.raises(ValueError, match='changed'):
            LocalClaudeStore('postgresql://test').manage('remove', str(uuid4()) if stale_id else identifier, revision)
    assert database.execute.call_count == 2


@pytest.mark.parametrize('client,base', [('claude', '/admin/chat-clients/local'), ('chatgpt', '/admin/chat-clients/local-chatgpt')])
def test_remove_redirects_only_after_success_and_manage_explains_installation(monkeypatch, client, base):
    """
    GIVEN a configured local Claude or ChatGPT connection whose installation is
      unfinished.
    WHEN the administrator opens Manage and attempts removal.
    THEN the page explains the setup state and only confirmed removal redirects to the
      connection list.
    """
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    app = FastAPI()
    add_audit_context(app)
    app.include_router(local_claude.router)
    http = TestClient(app)
    row = dict(installation_id=str(uuid4()), name='My desktop', complete=False)
    with patch.object(local_claude, 'store_for') as factory, patch.object(local_claude, 'DirectMcpStore') as direct:
        factory.return_value.get.return_value = row
        direct.return_value.get.return_value = dict(enabled=True, ready=True, revision=7, clients=[integration(client)])
        page = http.get(base + '/manage')
        assert page.status_code == 200
        for text in ['Revoke access', 'Disable connection', 'Remove', 'Resume setup', 'installing']:
            assert text in page.text
        response = http.post(base + '/manage', data=dict(action='remove', installation_id=row['installation_id'], revision='7'), follow_redirects=False)
        assert response.status_code == 303
        assert response.headers['location'] == '/admin/chat-clients?local_removed=' + client
        factory.return_value.manage.assert_called_once_with('remove', row['installation_id'], 7)
        factory.return_value.manage.side_effect = ValueError('Connection changed')
        response = http.post(base + '/manage', data=dict(action='remove', installation_id=row['installation_id'], revision='7'))
        assert response.status_code == 200
        assert 'Connection changed' in response.text
        assert 'location' not in response.headers


def test_four_connections_have_manage_and_remove_controls(monkeypatch):
    """
    GIVEN the local connection management case configured with template and local.
    WHEN template.render() runs.
    THEN html.count() equals 4 and label appears in html.
    """
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    template = local_claude.templates.env.get_template('admin/partials/chat_clients.html')
    local = dict(name='Local', complete=False, current=True, enabled=True, installation_id=str(uuid4()), direct_revision=7)
    remote = dict(id=str(uuid4()), name='Remote', enabled=True)
    html = template.render(local_setup=local, chatgpt_local_setup=local,
        clients=[dict(remote, provider='claude'), dict(remote, id=str(uuid4()), provider='openai')])
    assert html.count('<article') == 4
    assert html.count('>Manage connection</a>') == 4
    assert html.count('>Remove</button>') == 4
    for label in ['Claude Local', 'Claude Remote', 'ChatGPT Local', 'ChatGPT Remote']:
        assert label in html
    empty = template.render(local_setup=None, chatgpt_local_setup=None, clients=[])
    assert '<article' not in empty
