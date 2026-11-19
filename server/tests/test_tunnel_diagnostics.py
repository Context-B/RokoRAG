import io
from unittest.mock import Mock

from jinja2 import Environment, FileSystemLoader, select_autoescape

from mcp_service.manager import Manager
from mcp_service.tunnel_diagnostics import MARKER, TunnelDiagnostics, redact


def test_preserves_actionable_errors_and_long_identifiers():
    """
    GIVEN the tunnel diagnostics case configured with text.
    WHEN redact() runs.
    THEN preserves actionable errors and long identifiers.
    """
    text = 'status=400 code=invalid_target request_id=' + 'a' * 64 + ' resource=https://example.test/mcp error_description="Resource not allowed"'
    assert redact(text, 'runtime-key') == text


def test_masks_credentials_without_losing_error_fields():
    """
    GIVEN the tunnel diagnostics case configured with text.
    WHEN redact() runs.
    THEN the expected value is truthy and 'status=401 error=invalid_token' appears in
      result.
    """
    text = 'api_key="short" access_token=abc status=401 error=invalid_token key=runtime-key'
    result = redact(text, 'runtime-key')
    assert 'short' not in result and 'abc' not in result and 'runtime-key' not in result
    assert 'status=401 error=invalid_token' in result
    assert redact('Authorization: Bearer abc.def error=invalid_token', '') == 'Authorization: Bearer [redacted] error=invalid_token'
    result = redact('https://user:pass@example.test/oauth?code=abc&resource=https://example.test/mcp&state=xyz', '')
    assert 'user:pass' not in result and 'abc' not in result and 'xyz' not in result
    assert 'resource=https://example.test/mcp' in result


def test_drains_output_bounds_history_and_discards_oversized_lines():
    """
    GIVEN the tunnel diagnostics case configured with reader.
    WHEN reader.is_alive() runs.
    THEN reader.is_alive() is false or empty and 'Oversized output line omitted' appears
      in output.snapshot().
    """
    output = TunnelDiagnostics()
    data = b'x' * 9000 + b'\n' + b'error=invalid_target\n'
    reader = output.capture(io.BytesIO(data), '')
    reader.join(timeout=2)
    assert not reader.is_alive()
    assert 'Oversized output line omitted' in output.snapshot()
    assert 'error=invalid_target' in output.snapshot()
    for index in range(30):
        output.add(f'event {index}')
    assert len(output.snapshot().splitlines()) == 20
    assert 'event 29' in output.snapshot()


def test_failure_output_survives_child_removal_and_is_html_escaped():
    """
    GIVEN the tunnel diagnostics case configured with store and manager.
    WHEN render() runs.
    THEN failure output survives child removal and is html escaped.
    """
    store = Mock()
    manager = Manager(store, Mock())
    output = TunnelDiagnostics()
    output.add('status=400 error=invalid_target <script>alert(1)</script>')
    manager.diagnostics['test'] = output
    manager.stop('test')
    manager.report({'id': 'test'}, 'failed', 'Tunnel exited.')
    message = store.report.call_args.args[2]
    assert MARKER in message and 'invalid_target' in message
    environment = Environment(loader=FileSystemLoader('console/templates'), autoescape=select_autoescape())
    rendered = environment.get_template('admin/partials/chat_connection_status.html').render(client={
        'id': 'test', 'provider': 'openai', 'manager_current': True, 'state': 'failed',
        'message': message, 'test_result': '', 'enabled': True})
    assert 'Recent tunnel client output' in rendered
    assert 'invalid_target' in rendered
    assert '<script>' not in rendered and '&lt;script&gt;' in rendered


def test_controlplane_auth_failure_overrides_ready_and_successful_diagnostics():
    """
    GIVEN the tunnel diagnostics case configured with store and manager.
    WHEN render() runs.
    THEN args.args[1] equals 'failed' and 'Cloudflare rejected' appears in args.args[2].
    """
    store = Mock()
    manager = Manager(store, Mock())
    output = TunnelDiagnostics()
    manager.diagnostics['test'] = output
    output.add('ERR failed to authenticate tunnel credentials: 401 Unauthorized')
    # The failure must survive the bounded output ring and local readiness.
    for _ in range(25):
        output.add('INFO local health status_code=200')
    manager.report({'id': 'test'}, 'connected', test_result='Tunnel diagnostics passed')
    args = store.report.call_args
    assert args.args[1] == 'failed'
    assert 'Cloudflare rejected' in args.args[2]
    assert 'failed' in args.kwargs['test_result']
    environment = Environment(loader=FileSystemLoader('console/templates'), autoescape=select_autoescape())
    rendered = environment.get_template('admin/partials/chat_connection_status.html').render(client={
        'id': 'test', 'provider': 'openai', 'manager_current': True, 'state': args.args[1],
        'message': args.args[2], 'test_result': 'Tunnel diagnostics passed', 'enabled': True})
    assert "I'm ready" not in rendered
    assert 'Tunnel diagnostics passed' not in rendered
    assert 'Cloudflare rejected' in rendered
    output.begin_attempt()
    manager.report({'id': 'test'}, 'connected')
    assert store.report.call_args.args[1] == 'connected'


def test_local_oauth_challenges_do_not_poison_cloudflare_status():
    """
    GIVEN the tunnel diagnostics fixtures used by this case.
    WHEN output.cloudflare_authentication_failure() runs.
    THEN output.cloudflare_authentication_failure() is false or empty and
      output.cloudflare_authentication_failure() is truthy.
    """
    output = TunnelDiagnostics()
    output.add('component=oauth status_code=401')
    assert not output.cloudflare_authentication_failure()
    output.add('invalid tunnel secret')
    assert output.cloudflare_authentication_failure()
