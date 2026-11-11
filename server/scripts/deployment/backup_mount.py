"""Administrator-owned remote mount, with pinned filesystem handles for I/O.

The container also checks its own mount before starting Databasus. A private
bind pins that filesystem for the container lifetime; host unmounts cannot
reveal an ordinary local directory inside a running backup task.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

from scripts.deployment.installation_paths import installation_directory

FILESYSTEMS = {'nfs', 'nfs4', 'cifs', 'fuse.sshfs'}
TARGET = '/databasus-data/backups'


def directory(config):
    return installation_directory(config['stack']) / 'backup-storage'


def profile_path(config):
    return installation_directory(config['stack']) / 'backups' / 'mount.json'


def unescape(value):
    return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), value)


def mount_record(content, path, mount_id=None):
    for line in content.splitlines():
        before, separator, after = line.partition(' - ')
        fields, tail = before.split(), after.split()
        if not separator or len(fields) < 6 or len(tail) < 3:
            continue
        if unescape(fields[4]) != str(path) or (mount_id is not None and fields[0] != str(mount_id)):
            continue
        if tail[0] not in FILESYSTEMS or 'rw' not in fields[5].split(','):
            raise ValueError('The backup location must be a writable NFS, SMB or SSHFS mount.')
        return dict(filesystem=tail[0], source=unescape(tail[1]))
    raise ValueError('The required remote backup filesystem is not mounted. Local fallback is forbidden.')


@contextmanager
def mounted(path, expected=None):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError('The backup mount must not contain symbolic links.')
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = Path(f'/proc/self/fdinfo/{fd}').read_text()
        mount_id = next(line.split()[1] for line in info.splitlines() if line.startswith('mnt_id:'))
        actual = mount_record(Path('/proc/self/mountinfo').read_text(), path, mount_id)
        if expected and actual != expected:
            raise ValueError('The mounted backup filesystem differs from the enrolled destination.')
        yield fd, actual
    finally:
        os.close(fd)


def inspect(config):
    with mounted(directory(config)) as (_, identity):
        return identity


class Mounted:
    def __init__(self, config, expected):
        self.path, self.expected = directory(config), expected

    @contextmanager
    def namespace(self):
        with mounted(self.path, self.expected) as (fd, _):
            try:
                os.mkdir('rokorag-recovery', mode=0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open('rokorag-recovery', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                yield child
            finally:
                os.close(child)

    @staticmethod
    def name(value):
        if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,199}', value):
            raise ValueError('Invalid recovery object name.')
        return value

    def probe(self):
        name, data = 'probe-' + secrets.token_hex(16), secrets.token_bytes(4096)
        with self.namespace() as directory_fd:
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
            try:
                with os.fdopen(fd, 'w+b') as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                    stream.seek(0)
                    if stream.read() != data:
                        raise ValueError('Remote storage returned different probe contents.')
            finally:
                os.unlink(name, dir_fd=directory_fd)
            try:
                os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise ValueError('The remote probe still exists after deletion.')
        return hashlib.sha256(data).hexdigest()

    def upload(self, path, name):
        import shutil
        name = self.name(name)
        temporary = '.upload-' + secrets.token_hex(16)
        with self.namespace() as directory_fd:
            fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
            try:
                with Path(path).open('rb') as source, os.fdopen(fd, 'wb') as target:
                    shutil.copyfileobj(source, target)
                    target.flush()
                    os.fsync(target.fileno())
                # Jobs are serialized and package names contain a random UUID.
                # Rename works on shares that do not implement hard links (SSHFS
                # and some SMB servers), and only publishes completed packages.
                try:
                    os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise FileExistsError('The recovery package already exists.')
                os.rename(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory_fd)
                except FileNotFoundError:
                    pass

    def download(self, name, path, max_bytes=4 * 1024**3):
        with self.namespace() as directory_fd:
            fd = os.open(self.name(name), os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
            with os.fdopen(fd, 'rb') as source, Path(path).open('xb') as target:
                count = 0
                while data := source.read(1024 * 1024):
                    count += len(data)
                    if count > max_bytes:
                        raise ValueError('The remote recovery package exceeds its download budget.')
                    target.write(data)

    def delete(self, name):
        with self.namespace() as directory_fd:
            os.unlink(self.name(name), dir_fd=directory_fd)

    def list_packages(self):
        from datetime import datetime, timezone
        with self.namespace() as directory_fd:
            result = []
            for name in os.listdir(directory_fd):
                if re.fullmatch(r'package-[0-9TZ-]+-[a-f0-9]{32}\.tar\.age', name):
                    info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    import stat
                    if stat.S_ISREG(info.st_mode):
                        result.append(dict(name=name, size=info.st_size, modified=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()))
            return sorted(result, key=lambda item: item['name'], reverse=True)


def configure(config, stack, assets):
    """Render host state into a guarded bind, without changing the vendor image."""
    service = stack['services'].get('databasus')
    if not service or not profile_path(config).exists():
        return
    profile = json.loads(profile_path(config).read_text())
    if (set(profile) != {'filesystem', 'source'} or profile['filesystem'] not in FILESYSTEMS
            or not isinstance(profile['source'], str) or not profile['source']
            or any(ord(c) < 32 for c in profile['source'])):
        raise ValueError('Invalid enrolled backup mount identity.')
    from scripts.deployment import docker_operations as operations
    content = (operations.ROOT / 'deployment/swarm/backup-mount-guard.sh').read_bytes().replace(b'\r\n', b'\n')
    key = 'config_' + operations.digest(content)[:20]
    assets[key] = content
    stack['configs'][key] = dict(external=True, name=config['stack'] + '_' + key)
    service.setdefault('configs', []).append(dict(source=key, target='/run/configs/backup-mount-guard.sh'))
    service.setdefault('volumes', []).append(dict(type='bind', source=str(directory(config)), target=TARGET,
                                                 bind=dict(propagation='rprivate')))
    # mountinfo escapes space, tab, newline and backslash in its fields.
    source = profile['source'].replace('\\', '\\134').replace(' ', '\\040')
    service.setdefault('environment', {}).update(ROKORAG_BACKUP_MOUNT_SOURCE=source,
                                                ROKORAG_BACKUP_MOUNT_FSTYPE=profile['filesystem'], PUID='999', PGID='999')
    service['entrypoint'] = ['/bin/sh', '/run/configs/backup-mount-guard.sh']
