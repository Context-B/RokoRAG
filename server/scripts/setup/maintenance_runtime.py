"""Install the small host maintenance runtime without copying bundled images."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil


def install(source):
    if os.name == 'nt' or os.geteuid() != 0:
        raise ValueError('Install the Linux maintenance runtime as root.')
    source = Path(source).resolve()
    digest = hashlib.sha256()
    directories = ('scripts', 'shared', 'deployment', 'app', 'rokorag')
    files = ('pyproject.toml', 'uv.lock', 'rokorag.local.toml', 'release-manifest.json')
    def included(path):
        return not {'__pycache__', '.venv', 'node_modules', '.git'}.intersection(path.parts) and path.suffix not in {'.pyc', '.tar', '.zip'}
    selected = [path for folder in directories for path in sorted((source / folder).rglob('*'))
                if path.is_file() and included(path.relative_to(source))]
    selected += [source / name for name in files if (source / name).exists()]
    for path in selected:
        digest.update(path.relative_to(source).as_posix().encode())
        digest.update(path.read_bytes())
    destination = Path('/opt/rokorag') / ('runtime-' + digest.hexdigest()[:20])
    for directory in (Path('/opt'), destination.parent, destination):
        if directory.is_symlink() or (directory.exists() and (directory.stat().st_uid != 0 or directory.stat().st_mode & 0o022)):
            raise ValueError(f'Maintenance code requires a root-owned directory without group/world write access: {directory}')
    destination.mkdir(parents=True, exist_ok=True, mode=0o755)
    for path in selected:
        target = destination / path.relative_to(source)
        if target.is_symlink() or any(parent.is_symlink() for parent in target.parents):
            raise ValueError('Maintenance runtime cannot contain symbolic links.')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    print(install(parser.parse_args().source))
