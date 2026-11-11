"""Run the ChatGPT listener only while Native's configuration lease is valid."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from urllib.request import urlopen

from shared.openai_runtime import read

HEALTH = Path('/tmp/rokorag-openai-supervisor-health')


class Supervisor:
    def __init__(self):
        self.child = None
        self.configuration = None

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
        self.configuration = None

    def tick(self):
        configuration = read()
        target = (configuration['mode'], configuration['origin'])
        if target != self.configuration or self.child is not None and self.child.poll() is not None:
            self.stop()
        if target[0] == 'cloudflare' and self.child is None:
            env = dict(os.environ)
            env.update(ROKORAG_CHAT_ISSUER=target[1], ROKORAG_CHAT_RESOURCE=target[1] + '/mcp',
                       ROKORAG_CHAT_PROVIDER='openai')
            self.child = subprocess.Popen([sys.executable, '-m', 'mcp_service'], env=env)
            self.configuration = target
        if target[0] == 'waiting':
            HEALTH.touch()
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
