"""Run WSL commands through the selected account's administrator-only local pipe."""
import argparse
import base64
import json
import re
import subprocess
import sys
from pathlib import Path


def validate_sid(sid):
    if not isinstance(sid, str) or not re.fullmatch(r'S-1-5-21-(?:\d+-){3}\d+', sid):
        raise ValueError('Expected an ordinary Windows runtime account SID.')
    return sid


def prefix(sid=None):
    if not sid:
        return ['wsl.exe']
    validate_sid(sid)
    return [sys.executable, str(Path(__file__).resolve()), '--sid', sid, '--']


def invoke(sid, arguments, data=b'', timeout=1800):
    validate_sid(sid)
    helper = Path(__file__).with_name('runtime-wsl.ps1')
    request = {'arguments': list(arguments), 'input': base64.b64encode(data).decode(),
               'timeout': int(timeout * 1000)}
    result = subprocess.run(
        ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(helper),
         '-RuntimeSid', sid], input=json.dumps(request), text=True, capture_output=True,
        timeout=timeout + 45, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise ValueError('Runtime WSL task unavailable. Run elevated setup to verify the account credentials and task.')
    response = json.loads(result.stdout)
    if response.get('error'):
        raise ValueError(response['error'])
    return (int(response['code']), base64.b64decode(response['stdout'], validate=True),
            base64.b64decode(response['stderr'], validate=True))


def configure(path, sid):
    from scripts.deployment.docker_operations import write_json
    validate_sid(sid)
    document = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    previous = document.get('wsl_runtime_sid')
    if previous and previous != sid:
        raise ValueError('Existing Docker installation uses another runtime account. Account migration is required.')
    if not document.get('wsl_distribution'):
        raise ValueError('Runtime account routing requires a WSL Docker target.')
    document['wsl_runtime_sid'] = sid
    write_json(Path(path), document)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sid', required=True)
    parser.add_argument('--configure', type=Path)
    parser.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        if args.configure:
            configure(args.configure, args.sid)
            return 0
        arguments = args.arguments
        if arguments[:1] == ['--']:
            arguments = arguments[1:]
        # Parent subprocess.run(input=...) supplies a closed pipe; otherwise an
        # interactive console contributes no input.
        data = b'' if sys.stdin.isatty() else sys.stdin.buffer.read()
        code, stdout, stderr = invoke(args.sid, arguments, data)
        sys.stdout.buffer.write(stdout)
        sys.stderr.buffer.write(stderr)
        return code
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
