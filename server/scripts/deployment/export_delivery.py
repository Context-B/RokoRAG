"""Isolated filesystem operations: a slow network mount never owns the Console thread."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import uuid

from scripts.deployment import export_storage as storage
from scripts.deployment.backup_package import checksum


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def check(path, expected):
    actual = storage.inspect(path, remote=True)
    if expected and actual != expected:
        raise storage.ExportError('Export mount is missing or changed; local fallback is refused.')
    return actual


def probe(path):
    first = path / ('.probe-' + uuid.uuid4().hex)
    second = first.with_suffix('.renamed')
    data = os.urandom(4096)
    try:
        with first.open('xb') as output:
            output.write(data); output.flush(); os.fsync(output.fileno())
        if first.read_bytes() != data:
            raise storage.ExportError('Export storage read-back failed.')
        first.rename(second)
        sync_directory(path)
    finally:
        first.unlink(missing_ok=True); second.unlink(missing_ok=True)


def operation(value):
    path = Path(value['path'])
    action = value['action']
    # Custom remote directories must already exist; never mkdir through a lost mount.
    filesystem = check(path, value.get('expected'))
    if action == 'probe':
        probe(path)
    elif action == 'deliver':
        source = Path(value['source'])
        name = value['name']
        if Path(name).name != name or not name.endswith('.tar.age'):
            raise storage.ExportError('Invalid export filename.')
        target, temporary = path / name, path / ('.' + name + '.partial')
        expected_hash, size = value['sha256'], value['size']
        if target.is_symlink() or temporary.is_symlink():
            raise storage.ExportError('Export output was replaced by a symbolic link.')
        if target.exists():
            if target.stat().st_size != size or checksum(target) != expected_hash:
                raise storage.ExportError('A conflicting completed export exists; it was not overwritten.')
        else:
            storage.rollover(path, value['installation_id'], value['policy'], required=size)
            temporary.unlink(missing_ok=True)  # Only this pending job's temporary name.
            try:
                digest = hashlib.sha256()
                with source.open('rb') as input_file, temporary.open('xb') as output:
                    while block := input_file.read(4 * 1024 * 1024):
                        check(path, filesystem)
                        storage.require_space(path, value['policy'])
                        output.write(block); digest.update(block)
                    output.flush(); os.fsync(output.fileno())
                if digest.hexdigest() != expected_hash or temporary.stat().st_size != size or checksum(temporary) != expected_hash:
                    raise storage.ExportError('Export checksum verification failed.')
                check(path, filesystem)
                if target.exists():
                    raise storage.ExportError('Export destination appeared during transfer; retry to reconcile.')
                temporary.rename(target)
                sync_directory(path)
            finally:
                temporary.unlink(missing_ok=True)
        check(path, filesystem)
        # Sync even when reconciling a publication interrupted before acknowledgment.
        with target.open('r+b') as completed:
            os.fsync(completed.fileno())
        sync_directory(path)
        warning = ''
        try:
            storage.rollover(path, value['installation_id'], value['policy'])
        except (OSError, ValueError):
            warning = 'Export completed; retention or the capacity check failed.'
        return {'delivered': True, 'warning': warning}
    elif action != 'status':
        raise storage.ExportError('Unknown storage operation.')
    usage = shutil.disk_usage(path)
    return {'filesystem': filesystem, 'free_bytes': usage.free, 'total_bytes': usage.total, 'device': path.stat().st_dev}


def main():
    os.umask(0o077)
    try:
        value = json.load(sys.stdin)
        result = operation(value)
    except Exception as error:
        result = {'error': str(error) if isinstance(error, storage.ExportError) else
                  'Export filesystem operation failed. Check mount availability, permissions and durability support.'}
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
