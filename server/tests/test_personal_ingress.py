"""Canonical sign-in changes preserve HTTPS and can be recovered from the host."""
from contextlib import nullcontext
import json
import threading
from unittest.mock import Mock

import pytest

from scripts.deployment.ingress_manager import Manager
from shared.ingress import public_urls


@pytest.fixture
def manager(tmp_path):
    value = object.__new__(Manager)
    value.root = tmp_path
    value.config = {'stack': 'test-stack'}
    value.settings = tmp_path / 'settings.json'
    value.lock = threading.Lock()
    value.maintenance_lock = nullcontext
    value.settings.write_text(json.dumps({'ingress': {
        'version': 1, 'mode': 'generated', 'hostname': 'server.example.com',
        'revision': 'a' * 32, 'identity_origin': 'https://chat.example.com'}}))
    value.status = Mock(return_value={'ok': True})
    value.deploy_profile = Mock()
    return value


def test_legacy_login_origin_command_cannot_switch_addresses(manager):
    """
    GIVEN the personal ingress fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN legacy login origin command cannot switch addresses.
    """
    with pytest.raises(ValueError, match='connection-specific'):
        manager.operation('login-origin', {'origin': 'https://another.example.com'})
    manager.deploy_profile.assert_not_called()
    assert not manager.lock.locked()


def test_legacy_profile_drops_override_without_changing_certificate(manager):
    """
    GIVEN the personal ingress case configured with profile.
    WHEN validate() runs.
    THEN 'identity_origin' is absent from migrated and migrated['revision'] equals
      profile['revision'].
    """
    from shared.ingress import validate
    profile = json.loads(manager.settings.read_text())['ingress']
    migrated = validate(profile)
    assert 'identity_origin' not in migrated
    assert migrated['revision'] == profile['revision']
    assert public_urls(migrated)['KEYCLOAK_PUBLIC_URL'] == 'https://server.example.com/identity'


def test_persisted_configuration_removes_legacy_override(manager):
    """
    GIVEN the personal ingress case configured with document.
    WHEN persistent_configuration() runs.
    THEN persisted configuration removes legacy override.
    """
    from shared.public_urls import persistent_configuration
    document = json.loads(manager.settings.read_text())
    document['settings'] = {'KEYCLOAK_PUBLIC_URL': 'https://chat.example.com/identity'}
    migrated = persistent_configuration(document)
    assert 'identity_origin' not in migrated['ingress']
    assert 'KEYCLOAK_PUBLIC_URL' not in migrated['settings']
