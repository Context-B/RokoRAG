"""Restore watched-root and chat configuration through the application gateway."""
import json
import logging
import os
from pathlib import Path
import signal
import sys
import threading
import time
import re

from shared.native_gateway import GatewayClient
from shared.native_enrollment import EnrollmentError, NativeConnectionError
from app.services.native_recovery import NativeRecovery

HEALTH = Path('/tmp/native-configuration-live')
READY = Path('/tmp/native-configuration-ready')
FAILURE = Path('/tmp/native-configuration-failure')

# Reviewed application-generated diagnostics; never log arbitrary response bodies.
SYNC_ERRORS = {
    'NATIVE_RECOVERY_RESPONSE_INVALID': 'Native recovery status has an invalid response schema. Check Native/application compatibility.',
    'NATIVE_RECOVERY_NOT_READY': 'Native did not acknowledge roots/chat configuration. Check Native logs for the rejected configuration.',
    'CHAT_CONFIGURATION_CHANGED_RETRY': 'Chat configuration changed during synchronization; retrying with the latest settings.',
    'CHAT_CONFIGURATION_NOT_READY': 'Native chat acknowledgement does not match the requested configuration. Check Native/application compatibility and Native logs.',
    'ROOT_CONFIGURATION_RESPONSE_INVALID': 'Native folder configuration response is invalid. Check Native/application compatibility and Native logs.',
    'CHAT_CONTROLLER_CONFLICT: authorize replacement on Native and pair the intended controller.':
        'CHAT_CONTROLLER_CONFLICT: Native chat configuration belongs to another controller. Authorize replacement on Native and pair the intended controller.',
}


def log_sync_failure(error):
    detail = str(error) if isinstance(error, NativeConnectionError) else type(error).__name__
    if isinstance(error, EnrollmentError):
        message = str(error)
        if message in SYNC_ERRORS:
            detail = message.split(':', 1)[0] + ': ' + SYNC_ERRORS[message]
        elif re.fullmatch(r'(NATIVE_RECOVERY|ROOT_CONFIGURATION|CHAT_CONFIGURATION)_HTTP_[1-5][0-9]{2}', message):
            detail = message + ': Native rejected this operation. Check Native authorization and server logs.'
    # Preserve failure locations without exception text, source lines, or locals:
    # even a standard formatted traceback can include sensitive exception text.
    frames = []
    trace = error.__traceback__
    while trace is not None:
        code = trace.tb_frame.f_code
        frames.append(f'{Path(code.co_filename).name}:{trace.tb_lineno} ({code.co_name})')
        trace = trace.tb_next
    if frames:
        detail += ' | failure path: ' + ' -> '.join(frames)
    logging.warning('Native configuration synchronization failed in this container: %s; '
                    'retrying in 30 seconds.', detail)
    return detail


def main():
    if '--health' in sys.argv:
        return 0 if HEALTH.exists() and time.time() - HEALTH.stat().st_mtime < 180 else 1
    if '--ready' in sys.argv:
        if READY.exists() and time.time() - READY.stat().st_mtime < 180:
            print('READY')
            return 0
        print(FAILURE.read_text() if FAILURE.exists() else 'Native configuration has not synchronized yet.')
        return 1
    logging.basicConfig(level=logging.INFO)
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    recovery = NativeRecovery(json.loads(os.environ['ROKORAG_NATIVE_CHAT_CONFIGURATION']),
        runtime_file=os.environ.get('ROKORAG_CLAUDE_RUNTIME_FILE'),
        mcp_enabled=os.environ.get('MCP_ENABLED') == 'true')
    while not stopped.is_set():
        try:
            recovery.synchronize(GatewayClient())
            READY.touch()
            FAILURE.unlink(missing_ok=True)
        except Exception as error:
            READY.unlink(missing_ok=True)
            FAILURE.write_text(log_sync_failure(error))
        finally:
            HEALTH.touch()
        stopped.wait(30)
    return 0


if __name__ == '__main__':
    sys.exit(main())
