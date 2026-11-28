"""Small lifecycle entry points for bundles and the permanent Linux runtime."""
from pathlib import Path
import shlex

ACTIONS = ('start', 'stop', 'restart', 'reset')
WINDOWS_ACTIONS = (*ACTIONS, 'clear-configuration-and-restart')


def write_launchers(destination, runtime=None):
    """Write release launchers or Linux-only launchers for an installed runtime."""
    destination = Path(destination)
    if runtime is None:
        (destination / 'uninstall.ps1').write_text(
            "$ErrorActionPreference = 'Stop'\n"
            "try {\n"
            "    . (Join-Path $PSScriptRoot 'scripts/setup/uninstall-native.ps1')\n"
            "    Uninstall-NativeApplication\n"
            "    exit 0\n"
            "} catch { Write-Host $_.Exception.Message -ForegroundColor Yellow; exit 1 }\n")
    for action in (*ACTIONS, 'restore'):
        shell = destination / f'{action}.sh'
        if shell.is_symlink():
            raise ValueError(f'Refusing to overwrite linked launcher: {shell}')
        root = (f'root={shlex.quote(str(runtime))}' if runtime else
                'root=$(cd "$(dirname "$0")" && pwd)')
        command = '"$root/scripts/restore.sh"' if action == 'restore' else f'"$root/scripts/lifecycle.sh" {action}'
        shell.write_text(f'#!/usr/bin/env bash\nset -euo pipefail\n{root}\n'
                         f'exec bash {command} "$@"\n', newline='\n')
        shell.chmod(0o755)
    if runtime is None:
        for action in WINDOWS_ACTIONS:
            (destination / f'{action}.ps1').write_text(
                f'& (Join-Path $PSScriptRoot "scripts/lifecycle.ps1") -Action \'{action}\'\nexit $LASTEXITCODE\n')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--runtime', type=Path)
    args = parser.parse_args()
    write_launchers(args.destination, args.runtime)
