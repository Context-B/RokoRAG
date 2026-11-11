"""Pinned optional model downloads. Only reviewed manifest IDs are accepted.

Published revisions are immutable; interrupted transfers remain in staging.
This directory is deliberately outside installation and application volumes.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
import uuid
from urllib.request import Request, urlopen

ROOT = Path(os.environ.get('ROKORAG_MODEL_CACHE', '/var/lib/rokorag/models'))
MANIFEST = Path(__file__).with_name('docling-models.json')


def specification(model):
    return json.loads(MANIFEST.read_text())['models'][model]


def location(model, root=ROOT):
    return Path(root) / model / specification(model)['revision']


def _write(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value), encoding='utf-8')
    temporary.replace(path)


def status(model, root=ROOT):
    spec = specification(model)
    directory = location(model, root)
    total = sum(f['bytes'] for f in spec['files'])
    try:
        ready = json.loads((directory / 'ready.json').read_text())
        if ready.get('revision') == spec['revision'] and all(
                (directory / f['path']).is_file() and (directory / f['path']).stat().st_size == f['bytes']
                for f in spec['files']):
            return {'state': 'ready', 'bytes': total, 'total_bytes': total}
    except (OSError, ValueError):
        pass
    try:
        result = json.loads((directory.parent / 'status.json').read_text())
        if result.get('revision') != spec['revision']:
            raise ValueError('Different model revision')
        if result.get('state') == 'ready':
            return {'state': 'failed', 'bytes': 0, 'total_bytes': total,
                    'message': 'Published model files are missing or incomplete; preparation will retry.'}
        return {**result, 'total_bytes': total}
    except (OSError, ValueError):
        return {'state': 'not downloaded', 'bytes': 0, 'total_bytes': total}


def prepare(model, root=ROOT, *, opener=urlopen, progress=None):
    """Serialize publishers on Linux; resume verified HTTPS downloads safely."""
    import fcntl
    spec = specification(model)
    destination = location(model, root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Model weights are public assets mounted read-only by non-root inference
    # containers. Explicit modes must not depend on setup's inherited umask.
    Path(root).chmod(0o755)
    destination.parent.chmod(0o755)
    with (destination.parent / 'download.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if status(model, root)['state'] == 'ready':
            _readable_revision(destination, spec)
            return
        staging = destination.with_name(destination.name + '.partial')
        staging.mkdir(exist_ok=True)
        staging.chmod(0o755)
        destination.parent.chmod(0o755)
        def report(state, count=0, message=''):
            _write(destination.parent / 'status.json', {'state': state, 'bytes': count,
                'revision': spec['revision'], 'updated_at': time.time(), 'message': message})
            if progress:
                progress(state, count, sum(item['bytes'] for item in spec['files']))
        try:
            remaining = sum(max(0, f['bytes'] - ((staging / f['path']).stat().st_size
                            if (staging / f['path']).exists() else 0)) for f in spec['files'])
            if shutil.disk_usage(staging).free < remaining + 64 * 1024**2:
                raise OSError('Insufficient model cache space')
            completed = 0
            for item in spec['files']:
                path = staging / item['path']
                if not path.resolve().is_relative_to(staging.resolve()) or not item['url'].startswith('https://'):
                    raise ValueError('Invalid reviewed model manifest')
                path.parent.mkdir(parents=True, exist_ok=True)
                for parent in path.parents:
                    if parent == staging:
                        break
                    parent.chmod(0o755)
                offset = path.stat().st_size if path.exists() else 0
                if offset > item['bytes']:
                    path.unlink()
                    offset = 0
                report('downloading', completed + offset)
                if offset < item['bytes']:
                    request = Request(item['url'], headers={'Range': f'bytes={offset}-'} if offset else {})
                    with opener(request, timeout=30) as response:
                        if not response.geturl().startswith('https://'):
                            raise ValueError('Model download redirected outside HTTPS')
                        append = offset and response.status == 206
                        if append and not response.headers.get('Content-Range', '').startswith(f'bytes {offset}-'):
                            raise ValueError('Invalid resumed download range')
                        count = offset if append else 0
                        with path.open('ab' if append else 'wb') as output:
                            while chunk := response.read(1024 * 1024):
                                count += len(chunk)
                                if count > item['bytes']:
                                    raise ValueError('Model exceeds its reviewed size')
                                output.write(chunk)
                                report('downloading', completed + count)
                report('verifying', completed + path.stat().st_size)
                with path.open('rb') as content:
                    valid = path.stat().st_size == item['bytes'] and hashlib.file_digest(content, 'sha256').hexdigest() == item['sha256']
                if not valid:
                    path.unlink()
                    raise ValueError('Model checksum mismatch; retry to download the file again')
                path.chmod(0o644)
                completed += item['bytes']
            _write(staging / 'ready.json', {'revision': spec['revision']})
            (staging / 'ready.json').chmod(0o644)
            # Preserve an incomplete prior publication for inspection; replace only
            # after its complete replacement is verified. Other revisions stay intact.
            if destination.exists():
                destination.rename(destination.with_name(destination.name + '.invalid-' + uuid.uuid4().hex))
            staging.rename(destination)
            _readable_revision(destination, spec)
            report('ready', completed)
        except Exception as error:
            report('failed', message=str(error))
            raise


def _readable_revision(directory, spec):
    """Repair only the published manifest's files, including cached revisions."""
    directory.chmod(0o755)
    for relative in ['ready.json', *(item['path'] for item in spec['files'])]:
        path = directory / relative
        if not path.resolve().is_relative_to(directory.resolve()):
            raise ValueError('Invalid reviewed model manifest')
        path.chmod(0o644)
        for parent in path.parents:
            if parent == directory:
                break
            parent.chmod(0o755)
