"""Bounded OAuth error diagnostics; redact credentials and never log full bodies."""
import json
import re
from uuid import UUID, uuid4
from urllib.parse import parse_qs

def sanitize(value, request_body=''):
    text = str(value)
    try:
        fields = parse_qs(request_body, max_num_fields=64)
    except ValueError:
        fields = {}
    for name, values in fields.items():
        if name != 'grant_type':
            for secret in values:
                if secret:
                    text = text.replace(secret, '[redacted]')
    text = re.sub(r'(?i)\bBearer\s+\S+', 'Bearer [redacted]', text)
    text = re.sub(r'(?i)((?:access_token|refresh_token|client_secret|client_assertion|authorization_code|code)\s*[=:]\s*)[^\s,;]+',
                  r'\1[redacted]', text)
    text = re.sub(r'\b[A-Za-z0-9_-]{40,}(?:\.[A-Za-z0-9_-]+)*\b', '[redacted]', text)
    return ''.join(c if c.isprintable() else ' ' for c in text)[:512]


def request_id(value):
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        return str(uuid4())


def grant_type(body):
    try:
        values = parse_qs(body, max_num_fields=32).get('grant_type', [])
    except ValueError:
        return 'unknown'
    return values[0] if len(values) == 1 and values[0] in {'refresh_token', 'authorization_code'} else 'unknown'


def error_code(body):
    value = body.get('error') if isinstance(body, dict) else None
    if value is None:
        return 'missing_error'
    return sanitize(value) if isinstance(value, str) else 'non_string_error'


def error_details(body, request_body=''):
    def shape(value, depth=0):
        if isinstance(value, dict) and depth < 2:
            return {sanitize(k, request_body): shape(v, depth + 1) for k, v in list(value.items())[:20]}
        return type(value).__name__
    details = {'shape': shape(body)}
    def collect(value, prefix='', depth=0):
        if not isinstance(value, dict) or depth > 2:
            return
        for name, item in list(value.items())[:20]:
            normalized = str(name).lower().replace('_', '')
            if normalized in {'error', 'errordescription', 'message', 'title', 'detail'} or (depth and normalized == 'code'):
                label = prefix + sanitize(name, request_body)
                if isinstance(item, str):
                    details[label] = sanitize(item, request_body)
                elif isinstance(item, dict):
                    collect(item, label + '.', depth + 1)
    collect(body)
    return json.dumps(details, ensure_ascii=True)
