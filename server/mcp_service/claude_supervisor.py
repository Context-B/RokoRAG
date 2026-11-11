# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Start the Claude listener only while Native's configuration lease is valid."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from urllib.request import urlopen

from shared.claude_runtime import read_origin

HEALTH = Path('/tmp/rokorag-claude-supervisor-health')


class Supervisor:
    def __init__(self):
        self.child = None
        self.origin = ''

    def stop(self):
        if self.child is not None:
            if self.child.poll() is None:
                self.child.terminate()
                try:
                    self.child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait()
            self.child = None
        self.origin = ''

    def tick(self):
        origin = read_origin()
        if origin != self.origin or self.child is not None and self.child.poll() is not None:
            self.stop()
        if origin and self.child is None:
            env = dict(os.environ, ROKORAG_CHAT_ISSUER=origin, ROKORAG_CHAT_RESOURCE=origin + '/mcp',
                       ROKORAG_CHAT_PROVIDER='claude')
            self.child = subprocess.Popen([sys.executable, '-m', 'mcp_service'], env=env)
            self.origin = origin
        if not origin:
            HEALTH.touch()  # Waiting for setup is a healthy supervisor state.
        else:
            try:
                with urlopen('http://127.0.0.1:8025/healthz', timeout=2) as response:
                    if response.status == 200:
                        HEALTH.touch()
            except OSError:
                pass


def main():
    if '--health' in sys.argv:
        return 0 if HEALTH.exists() and time.time() - HEALTH.stat().st_mtime < 15 else 1
    supervisor = Supervisor()
    stopping = False
    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        while not stopping:
            supervisor.tick()
            time.sleep(1)
    finally:
        supervisor.stop()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
