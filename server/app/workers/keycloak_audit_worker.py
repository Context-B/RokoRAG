"""Forward retained Keycloak events without blocking authentication on Native."""
import logging
from pathlib import Path
import signal
import sys
import threading
import time

from shared.keycloak_audit import connect, drain

HEALTH = Path('/tmp/keycloak-audit-live')


def main():
    if '--health' in sys.argv:
        return 0 if HEALTH.exists() and time.time() - HEALTH.stat().st_mtime < 180 else 1
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    delay = 5
    while not stopped.is_set():
        HEALTH.touch()
        try:
            with connect() as c:
                count = drain(c)
            delay = 5
        except Exception:
            # Never echo DB/RPC response bodies or credentials in exceptions.
            logging.warning('Keycloak audit forwarding unavailable; retained history will be retried. Check Native diagnostics.')
            count = 0
            delay = min(delay * 2, 60)
        HEALTH.touch()
        stopped.wait(0.1 if count == 20 else delay)
    return 0


if __name__ == '__main__':
    sys.exit(main())
