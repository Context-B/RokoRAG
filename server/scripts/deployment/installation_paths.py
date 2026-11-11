"""Machine-owned paths for installed release bundles; source checkouts stay isolated."""
import os
from pathlib import Path
import re
import sys


def installed_release(root):
    return (Path(root) / '.release-bundle').is_file()


def installation_directory(name='rokorag'):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', name):
        raise ValueError('Invalid installation name.')
    if sys.platform == 'win32':
        base = os.environ.get('ProgramData')
        if not base:
            raise ValueError('Windows ProgramData directory is unavailable.')
        base = Path(base) / 'RokoRAG'
    elif sys.platform == 'darwin':
        base = Path('/Library/Application Support/RokoRAG')
    elif sys.platform.startswith('linux'):
        base = Path('/var/lib/rokorag')
    else:
        raise ValueError(f'Unsupported installation platform: {sys.platform}')
    return base / 'installations' / name


def runtime_directory(root):
    return installation_directory() if installed_release(root) else Path(root) / '.local'


def settings_path(root):
    return installation_directory() / 'settings.json' if installed_release(root) else Path(root) / 'deployment/swarm/development.json'
