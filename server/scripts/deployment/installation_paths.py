"""Machine-owned paths for installed release bundles; source checkouts stay isolated."""
import os
from pathlib import Path
import re
import sys
from contextlib import contextmanager
from contextvars import ContextVar

_installation_base = ContextVar('installation_base', default=None)


@contextmanager
def installation_base(path):
    """Scope host-state lookups to a runtime-owned parent directory for one apply.

    The Windows executor supplies its protected absolute directory. Reset the
    override even after errors so subsequent Swarm operations retain their paths.
    """
    base = Path(path)
    if not base.is_absolute():
        raise ValueError('Expected an absolute installation state directory.')
    token = _installation_base.set(base)
    try:
        yield
    finally:
        _installation_base.reset(token)


def installed_release(root):
    return (Path(root) / '.release-bundle').is_file()


def service_code_root():
    """Return the module directory for persistent systemd units created during deployment.

    Setup runs the release's installer using the installed maintenance venv so
    image import can still read the release TAR. Services load the matching
    installed code, including after the extracted bundle has been removed.
    Source-tree callers continue to use their own module directory.
    """
    venv = Path(sys.prefix)
    if venv.name == '.venv' and venv.parent.parent == Path('/opt/rokorag') and venv.parent.name.startswith('runtime-'):
        return venv.parent
    return Path(__file__).resolve().parents[2]


def installation_directory(name='rokorag'):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', name):
        raise ValueError('Invalid installation name.')
    if _installation_base.get() is not None:
        return _installation_base.get() / name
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
