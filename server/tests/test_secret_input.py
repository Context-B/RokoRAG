import io
import sys
from types import SimpleNamespace

import pytest

from shared import secret_input, native_enrollment


@pytest.mark.parametrize(('text', 'expected'), [
    ('secret\r', 'secret'),
    ('secrex\x7ft\n', 'secret'),
    ('wrong\x15secret\r', 'secret'),
    ('x\bsecret\r', 'secret'),
    ('\x1b[200~secret\n\x1b[201~\r', 'secret'),
])
def test_input_feedback_does_not_echo_secret(text, expected):
    """
    GIVEN the secret input case configured with source.
    WHEN secret_input._read() runs.
    THEN input feedback does not echo secret.
    """
    source = iter(text)
    output = io.StringIO()
    assert secret_input._read(lambda: next(source, ''), output) == expected
    assert 'Input received - press Enter to continue' in output.getvalue()
    assert expected not in output.getvalue()


def test_feedback_arrives_before_submit_and_clearing_restores_empty_message():
    """
    GIVEN the secret input fixtures used by this case.
    WHEN output.getvalue() runs.
    THEN feedback arrives before submit and clearing restores empty message.
    """
    output = io.StringIO()
    def source():
        yield 'x'
        assert 'Input received' in output.getvalue()
        yield '\x15'
        assert output.getvalue().count('Waiting for input') == 2
        yield 'y'
        yield '\r'
    characters = source()
    assert secret_input._read(lambda: next(characters, ''), output) == 'y'


@pytest.mark.parametrize('ending', ['\r', '\x03', ''])
def test_posix_terminal_restored_on_submit_cancel_and_eof(monkeypatch, ending):
    """
    GIVEN secret input with the supplied ending cases.
    WHEN secret_input.read_secret() runs.
    THEN secret_input.read_secret() equals 's' and KeyboardInterrupt if ending == '/x03'
      else EOFError is raised.
    """
    original = [0, 0, 0, 63, 0, 0, [1, 0]]
    calls = []
    terminal = SimpleNamespace(ECHO=1, ECHONL=2, ICANON=4, ISIG=8, IEXTEN=16,
        VMIN=0, VTIME=1, TCSANOW=0, TCSAFLUSH=1,
        tcgetattr=lambda _: original,
        tcsetattr=lambda descriptor, when, settings: calls.append((when, settings)))
    monkeypatch.setitem(sys.modules, 'termios', terminal)
    source = iter(('s', ending))
    monkeypatch.setattr(secret_input, 'os', SimpleNamespace(name='posix', read=lambda *_: next(source, '').encode()))
    output = io.StringIO()
    monkeypatch.setattr(secret_input, 'sys', SimpleNamespace(
        stdin=SimpleNamespace(isatty=lambda: True, fileno=lambda: 9), stderr=output))
    if ending == '\r':
        assert secret_input.read_secret('Paste code:') == 's'
    else:
        with pytest.raises(KeyboardInterrupt if ending == '\x03' else EOFError):
            secret_input.read_secret('Paste code:')
    assert calls[0][1][3] & 31 == 0
    assert calls[-1] == (terminal.TCSAFLUSH, original)
    assert original[3] == 63


def test_invalid_code_stops_before_connection_and_never_prints_code(capsys, monkeypatch):
    """
    GIVEN the secret input fixtures used by this case.
    WHEN pytest.fail() runs.
    THEN invalid code stops before connection and never prints code.
    """
    monkeypatch.setattr(native_enrollment, 'bootstrap', lambda _: pytest.fail('invalid code must not connect'))
    values = iter(['private-invalid-code'])
    def prompt(_):
        value = next(values, None)
        if value is None:
            raise KeyboardInterrupt
        return value
    with pytest.raises(KeyboardInterrupt):
        native_enrollment.prompt_authorization(prompt, 'Paste:')
    output = capsys.readouterr().out
    assert 'Checking pairing code' in output
    assert 'Connecting' not in output
    assert 'private-invalid-code' not in output
    assert 'retry' in output


def test_pairing_retries_invalid_code_and_connection_failure(monkeypatch, capsys):
    """
    GIVEN the secret input case configured with values and attempts.
    WHEN native_enrollment.prompt_authorization() runs.
    THEN pairing retries invalid code and connection failure.
    """
    values = iter(['private-invalid', 'valid', 'valid'])
    code, identity = {'code': 'safe'}, {'instance_id': 'native'}
    def decode(value):
        if value != 'valid':
            raise native_enrollment.EnrollmentError('Invalid pairing code.')
        return code
    attempts = []
    def bootstrap(value):
        attempts.append(value)
        if len(attempts) == 1:
            raise native_enrollment.NativeConnectionError('Connection refused.')
        return identity
    monkeypatch.setattr(native_enrollment, 'decode_code', decode)
    monkeypatch.setattr(native_enrollment, 'bootstrap', bootstrap)
    assert native_enrollment.prompt_authorization(lambda _: next(values), 'Paste:') == (code, identity)
    assert len(attempts) == 2
    assert 'private-invalid' not in capsys.readouterr().out


def test_pairing_prompt_eof_does_not_retry():
    """
    GIVEN the secret input fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN pairing prompt eof does not retry.
    """
    def prompt(_):
        raise EOFError
    with pytest.raises(EOFError):
        native_enrollment.prompt_authorization(prompt, 'Paste:')


def test_noninteractive_input_is_rejected_without_reading(monkeypatch):
    """
    GIVEN the secret input fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN noninteractive input is rejected without reading.
    """
    monkeypatch.setattr(secret_input, 'sys', SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: False)))
    with pytest.raises(ValueError, match='interactive terminal'):
        secret_input.read_secret('Paste:')


def test_windows_console_input_ignores_function_keys_and_never_echoes(monkeypatch):
    """
    GIVEN the secret input case configured with characters.
    WHEN secret_input.read_secret() runs.
    THEN secret_input.read_secret() equals 'secret' and 'secret' is absent from
      output.getvalue().
    """
    characters = iter('\xe0Ksecret\r')
    monkeypatch.setitem(sys.modules, 'msvcrt', SimpleNamespace(getwch=lambda: next(characters)))
    monkeypatch.setattr(secret_input, 'os', SimpleNamespace(name='nt'))
    output = io.StringIO()
    monkeypatch.setattr(secret_input, 'sys', SimpleNamespace(
        stdin=SimpleNamespace(isatty=lambda: True), stderr=output))
    assert secret_input.read_secret('Paste:') == 'secret'
    assert 'secret' not in output.getvalue()
    assert 'Input received' in output.getvalue()
