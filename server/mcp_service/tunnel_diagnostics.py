"""Bounded, redacted tunnel output for the administrator's connection dialog."""
from collections import deque
from datetime import datetime, timezone
import re
from threading import Lock, Thread
from urllib.parse import quote

MARKER = '\n\nTunnel client output:\n'


def redact(line, secret):
    # Remove the resolved runtime key before parsing or truncating any output.
    if secret:
        for value in (secret, quote(secret, safe='')):
            line = line.replace(value, '[redacted]')
    line = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', line)
    # Keep endpoint paths, resource URLs and error descriptions available.
    line = re.sub(r'(https?://)[^\s/]+@', r'\1[redacted]@', line)
    line = re.sub(r'(?i)([?&#](?:code|state|access_token|refresh_token|id_token|client_secret|client_assertion|api_key)=)[^&\s"<>]*',
                  r'\1[redacted]', line)
    # Handle JSON and key=value output, including short credentials.
    names = r'api[_-]?key|access_token|refresh_token|id_token|client_secret|client_assertion|authorization_code|password|secret'
    line = re.sub(r'(?i)(["\']?\b(?:' + names + r')\b["\']?\s*[:=]\s*)("[^"\n]*"|\'[^\'\n]*\'|[^\s,;]+)',
                  r'\1[redacted]', line)
    line = re.sub(r'(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+', r'\1 [redacted]', line)
    line = re.sub(r'(?i)(["\']?\b(?:cookie|set-cookie)["\']?\s*[:=]\s*).*', r'\1[redacted]', line)
    return ''.join(c if c.isprintable() else ' ' for c in line).strip()


class TunnelDiagnostics:
    def __init__(self):
        self.lines = deque(maxlen=20)
        self.lock = Lock()
        self.cloudflare_auth_error = False

    def begin_attempt(self):
        with self.lock:
            self.cloudflare_auth_error = False

    def cloudflare_authentication_failure(self):
        with self.lock:
            return self.cloudflare_auth_error

    def add(self, text):
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
        with self.lock:
            if re.search(r'(?i)invalid tunnel secret|failed to authenticate.*(?:401|403|unauthorized)|tunnel credentials.*(?:invalid|unauthorized)', text):
                self.cloudflare_auth_error = True
            elif 'Registered tunnel connection' in text:
                self.cloudflare_auth_error = False
            self.lines.append(f'{stamp} {text}')

    def snapshot(self):
        with self.lock:
            return '\n'.join(self.lines)

    def capture(self, stream, secret):
        def drain():
            try:
                with stream:
                    while True:
                        line = stream.readline(8193)
                        if not line:
                            break
                        if len(line) > 8192:
                            # Never publish fragments of an oversized credential/body.
                            while line and not line.endswith(b'\n'):
                                line = stream.readline(8193)
                            self.add('[Oversized output line omitted]')
                            continue
                        text = redact(line.decode('utf-8', errors='replace'), secret)
                        if text.strip():
                            self.add(text)
            except (OSError, ValueError):
                self.add('[Tunnel output stream closed]')
        thread = Thread(target=drain, name='tunnel-diagnostics', daemon=True)
        thread.start()
        return thread
