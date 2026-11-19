"""Windows endpoint configuration must remain bound to one Native MCP provider."""
import pytest
from shared.windows_authentication import windows_authentication


def settings():
    return dict(ROKORAG_WINDOWS_AUTH_URL='https://native.example:7451/auth/windows/token',
                ROKORAG_WINDOWS_AUTH_CERTIFICATE=r'C:\RokoRAG\server.pem',
                ROKORAG_WINDOWS_AUTH_KEY=r'C:\RokoRAG\server-key.pem')


def test_disabled_by_default():
    """
    GIVEN the Windows authentication fixtures used by this case.
    WHEN windows_authentication() runs.
    THEN windows_authentication() is None.
    """
    assert windows_authentication({}) is None


def test_explicit_windows_paths_and_provider():
    """
    GIVEN the Windows authentication fixtures used by this case.
    WHEN windows_authentication() runs.
    THEN provider equals 'direct' and options['port'] equals 7451.
    """
    provider, options = windows_authentication(settings())
    assert provider == 'direct'
    assert options['port'] == 7451
    assert options['certificatePath'] == r'C:\RokoRAG\server.pem'


def test_options_reach_paired_claude_configuration():
    """
    GIVEN the Windows authentication fixtures used by this case.
    WHEN settings() runs.
    THEN result['claude']['windowsAuthentication']['publicUrl'] equals
      settings()['ROKORAG_WINDOWS_AUTH_URL'] and 'windowsAuthentication' is absent from
      result.
    """
    from shared.chat_configuration import chat_configuration
    config = dict(stack='test', settings=settings() | dict(
        MCP_IDENTITY_MODE='native_single_user', MCP_ENABLED='true',
        ROKORAG_WINDOWS_AUTH_PROVIDER='claude'))
    result = chat_configuration(config)
    assert result['claude']['windowsAuthentication']['publicUrl'] == settings()['ROKORAG_WINDOWS_AUTH_URL']
    assert 'windowsAuthentication' not in result


def test_listener_collision_rejected():
    """
    GIVEN the Windows authentication fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    from shared.chat_configuration import chat_configuration
    config = dict(stack='test', settings=settings() | dict(
        MCP_IDENTITY_MODE='native_single_user', ROKORAG_WINDOWS_AUTH_PROVIDER='claude',
        ROKORAG_WINDOWS_AUTH_PORT='7449'))
    with pytest.raises(ValueError, match='separate listener'):
        chat_configuration(config)


@pytest.mark.parametrize('key,value', [
    ('ROKORAG_WINDOWS_AUTH_URL', 'http://native.example/auth/windows/token'),
    ('ROKORAG_WINDOWS_AUTH_URL', 'https://user@native.example/auth/windows/token'),
    ('ROKORAG_WINDOWS_AUTH_PROVIDER', 'openai'),
    ('ROKORAG_WINDOWS_AUTH_BIND', 'not-an-ip'),
    ('ROKORAG_WINDOWS_AUTH_PORT', '74444'),
    ('ROKORAG_WINDOWS_AUTH_KEY', 'relative.pem'),
])
def test_invalid_configuration(key, value):
    """
    GIVEN Windows authentication with the supplied key, value cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    with pytest.raises(ValueError):
        windows_authentication(settings() | {key: value})
