from unittest.mock import MagicMock
from urllib.error import HTTPError, URLError

import pytest

from scripts.setup.verify_console import verify


CONFIG = {'settings': {'CONSOLE_PUBLIC_URL': 'http://console.example:18010'}}


def test_console_completion_checks_real_public_url():
    opener = MagicMock()
    opener.return_value.__enter__.return_value.status = 200
    verify(CONFIG, opener=opener)
    assert opener.call_args.args[0].full_url == CONFIG['settings']['CONSOLE_PUBLIC_URL']
    assert opener.call_args.kwargs['timeout'] == 15


@pytest.mark.parametrize('error, message', [
    (URLError('private detail'), 'Cannot reach Console URL'),
    (TimeoutError('private detail'), 'Cannot reach Console URL'),
    (HTTPError('url', 403, 'private detail', {}, None), 'HTTP 403'),
])
def test_console_completion_fails_with_actionable_safe_error(error, message):
    with pytest.raises(ValueError, match=message) as caught:
        verify(CONFIG, opener=MagicMock(side_effect=error))
    assert 'private detail' not in str(caught.value)


def test_console_completion_rejects_credentials_in_url():
    opener = MagicMock()
    with pytest.raises(ValueError, match='CONSOLE_PUBLIC_URL'):
        verify({'settings': {'CONSOLE_PUBLIC_URL': 'http://user:password@host'}}, opener=opener)
    opener.assert_not_called()
