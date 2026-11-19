from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts.deployment.install_workflow import InstallWorkflow
from scripts.deployment.requests import InstallRequest


def test_linux_install_hands_off_once_without_registration_file():
    """
    GIVEN the install workflow v2 case configured with ops and request.
    WHEN InstallWorkflow(request, ops).run() runs.
    THEN InstallWorkflow(request, ops).run() equals 0 and deployed.operation equals
      'setup'.
    """
    ops = Mock()
    ops.swarm.execute.return_value = 0
    request = InstallRequest(Path('settings.json'), role='docker', layout='two-machine')
    with patch('sys.platform', 'linux'):
        assert InstallWorkflow(request, ops).run() == 0
    deployed = ops.swarm.execute.call_args.args[0]
    assert deployed.operation == 'setup'
    assert deployed.native_integration == 'enable'
    assert deployed.config == request.config


def test_unsupported_host_stops_before_mutations():
    """
    GIVEN the install workflow v2 case configured with ops.
    WHEN pytest.raises() runs.
    THEN unsupported host stops before mutations.
    """
    ops = Mock()
    with patch('sys.platform', 'win32'), pytest.raises(ValueError, match='separate Linux'):
        InstallWorkflow(InstallRequest(Path('settings.json')), ops).run()
    assert not ops.mock_calls


def test_preview_is_forwarded_as_plan():
    """
    GIVEN the install workflow v2 case configured with ops.
    WHEN run() runs.
    THEN preview is forwarded as plan.
    """
    ops = Mock()
    with patch('sys.platform', 'linux'):
        InstallWorkflow(InstallRequest(Path('settings.json'), plan=True), ops).run()
    assert ops.swarm.execute.call_args.args[0].operation == 'plan'
