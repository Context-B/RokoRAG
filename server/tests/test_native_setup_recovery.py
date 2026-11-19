"""Setup recovery stays in the Native phase and preserves explicit trust choices."""
import json
from unittest.mock import Mock

import pytest

from scripts.deployment import native_setup
from scripts.deployment.deploy_workflow import DeploymentWorkflow
from scripts.deployment.requests import DeploymentRequest
from scripts.deployment.workflow import Outcome
from shared.native_enrollment import EnrollmentError


@pytest.fixture
def setup(tmp_path, monkeypatch):
    (tmp_path / 'identity.json').write_text(json.dumps({'endpoint': 'https://examplehost:7446'}))
    monkeypatch.setattr(native_setup.native_credentials, 'identity_directory', lambda config: tmp_path)
    monkeypatch.setattr(native_setup.sys.stdin, 'isatty', lambda: True)
    workflow = DeploymentWorkflow(DeploymentRequest(operation='setup', config=tmp_path / 'settings.json'), Mock())
    workflow.choices.config = {'native_agent': True}
    workflow.docker = Mock()
    workflow.saved = tmp_path / 'state.json'
    monkeypatch.setattr(native_setup.native_credentials, 'prepare', Mock())
    return workflow


def answers(monkeypatch, *values):
    iterator = iter(values)
    monkeypatch.setattr('builtins.input', lambda prompt: next(iterator))


def test_saved_connection_can_be_changed_before_enrollment(setup, monkeypatch, capsys):
    """
    GIVEN the native setup recovery case configured with change.
    WHEN setup.enrollment() runs.
    THEN setup.enrollment() is None and change receives the expected call.
    """
    change = Mock()
    monkeypatch.setattr(native_setup.native_credentials, 'change_endpoint', change)
    answers(monkeypatch, '2', ' 192.168.13.20 ')
    assert setup.enrollment() is None
    change.assert_called_once_with(setup.choices.config, 'https://192.168.13.20:7446')
    native_setup.native_credentials.prepare.assert_called_once()
    assert 'Saved - not yet verified' in capsys.readouterr().out


def test_container_failure_can_change_address_and_retry_without_restarting(setup, monkeypatch):
    """
    GIVEN the native setup recovery case configured with check and change.
    WHEN setup.native_connectivity() runs.
    THEN setup.native_connectivity() is None and check.call_count equals 2.
    """
    from scripts.deployment import native_preflight
    check = Mock(side_effect=[EnrollmentError('host not found: examplehost'), None])
    monkeypatch.setattr(native_preflight, 'check', check)
    change = Mock()
    monkeypatch.setattr(native_setup.native_credentials, 'change_endpoint', change)
    answers(monkeypatch, '2', '192.168.13.20')
    assert setup.native_connectivity() is None
    assert check.call_count == 2
    native_setup.native_credentials.prepare.assert_called_once()
    setup.ops.save_state.assert_called_once_with(setup.saved, setup.choices.config)


def test_replacement_is_explicit_and_uses_existing_protocol(setup, monkeypatch):
    """
    GIVEN the native setup recovery case configured with replacement.
    WHEN setup.enrollment() runs.
    THEN replacement is explicit and uses existing protocol.
    """
    replacement = Mock()
    monkeypatch.setattr(native_setup, 'replace_controller', replacement)
    answers(monkeypatch, '3', 'n', '3', 'Y')
    assert setup.enrollment() is None
    replacement.assert_called_once()
    assert 'compatibility' in replacement.call_args.kwargs


def test_failed_address_change_returns_to_menu(setup, monkeypatch):
    """
    GIVEN the native setup recovery case configured with change.
    WHEN setup.enrollment() runs.
    THEN failed address change returns to menu.
    """
    change = Mock(side_effect=EnrollmentError('Pinned Native identity does not match'))
    monkeypatch.setattr(native_setup.native_credentials, 'change_endpoint', change)
    answers(monkeypatch, '2', 'wrong-host', '4')
    assert setup.enrollment() is Outcome.CANCELLED
    native_setup.native_credentials.prepare.assert_not_called()


def test_enrollment_failure_can_retry(setup, monkeypatch):
    """
    GIVEN the native setup recovery fixtures used by this case.
    WHEN setup.enrollment() runs.
    THEN setup.enrollment() is None and
      native_setup.native_credentials.prepare.call_count equals 2.
    """
    native_setup.native_credentials.prepare.side_effect = [EnrollmentError('HTTP 403'), None]
    answers(monkeypatch, '1', '1')
    assert setup.enrollment() is None
    assert native_setup.native_credentials.prepare.call_count == 2


@pytest.mark.parametrize('address', ['big boy', 'https://examplehost:bad', 'https://[broken'])
def test_invalid_address_stays_in_setup(setup, monkeypatch, address):
    """
    GIVEN native setup recovery with the supplied address cases.
    WHEN setup.enrollment() runs.
    THEN invalid address stays in setup.
    """
    change = Mock()
    monkeypatch.setattr(native_setup.native_credentials, 'change_endpoint', change)
    answers(monkeypatch, '2', address, '4')
    assert setup.enrollment() is Outcome.CANCELLED
    change.assert_not_called()


@pytest.mark.parametrize('unattended', [True, False])
def test_automation_never_opens_recovery_menu(setup, monkeypatch, unattended):
    """
    GIVEN native setup recovery with the supplied unattended cases.
    WHEN pytest.raises() runs.
    THEN EnrollmentError is raised.
    """
    setup.request = DeploymentRequest(operation='setup', config=setup.request.config, yes=unattended)
    monkeypatch.setattr(native_setup.sys.stdin, 'isatty', lambda: unattended)
    native_setup.native_credentials.prepare.side_effect = EnrollmentError('Host not found')
    answers(monkeypatch)
    with pytest.raises(EnrollmentError, match='Host not found'):
        setup.enrollment()


def test_stop_after_container_failure_does_not_continue_deployment(setup, monkeypatch):
    """
    GIVEN the native setup recovery fixtures used by this case.
    WHEN setup.native_connectivity() runs.
    THEN stop after container failure does not continue deployment.
    """
    from scripts.deployment import native_preflight
    monkeypatch.setattr(native_preflight, 'check', Mock(side_effect=EnrollmentError('Timed out')))
    answers(monkeypatch, '4')
    assert setup.native_connectivity() is Outcome.CANCELLED
    native_setup.native_credentials.prepare.assert_not_called()
