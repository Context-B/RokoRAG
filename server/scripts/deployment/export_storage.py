"""Local staging, mounted export destinations and owned-package retention."""
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
from datetime import datetime, timezone, timedelta

GIB = 1024 ** 3


class ExportError(ValueError):
    """An operator-facing diagnostic containing no transport or secret data."""


def directory(config):
    from scripts.deployment.installation_paths import installation_directory
    installation_directory(config['stack'])  # Validate the name before constructing a path.
    return Path('/var/lib/rokorag-backups') / config['stack']


def paths(config):
    base = directory(config).as_posix()
    return validate_paths(config.get('backup_storage', {
        'staging_path': base + '/staging', 'export_path': base + '/exports'}))


def validate_paths(value):
    if not isinstance(value, dict) or set(value) != {'staging_path', 'export_path'}:
        raise ExportError('Specify staging_path and export_path for backup storage.')
    result = {}
    for key, name in value.items():
        if not isinstance(name, str) or not name.startswith('/') or any(c in name for c in '\\,\r\n\0'):
            raise ExportError('Backup paths must be absolute Linux paths without control characters.')
        path = PurePosixPath(name)
        runtime = Path(__file__).resolve().parents[2].as_posix()
        protected = ['/var/lib/docker', '/var/lib/postgresql', '/var/lib/rokorag/installations',
                     '/opt/rokorag', '/etc', '/proc', '/sys', '/dev', '/run']
        if runtime.startswith('/'):
            protected.append(runtime)
        if '..' in path.parts or str(path) == '/' or any(
            path == PurePosixPath(root) or PurePosixPath(root) in path.parents or path in PurePosixPath(root).parents
            for root in protected):
            raise ExportError('Backup paths must be dedicated directories outside application/database/system storage.')
        result[key] = str(path)
    a, b = map(PurePosixPath, (result['staging_path'], result['export_path']))
    if a == b or a in b.parents or b in a.parents:
        raise ExportError('Staging and export directories must not overlap.')
    return result


def inspect(root, *, remote=False):
    root = Path(root)
    if not root.is_absolute() or not root.is_dir() or root.resolve() != root:
        raise ExportError('Backup directory must exist and contain no symbolic links.')
    result = subprocess.run(['findmnt', '--json', '--target', str(root), '-o', 'TARGET,SOURCE,FSTYPE,UUID'],
                            capture_output=True, text=True, check=True)
    mounts = json.loads(result.stdout)['filesystems']
    allowed = {'ext4', 'xfs', 'cifs', 'nfs', 'nfs4'} if remote else {'ext4', 'xfs'}
    if len(mounts) != 1 or mounts[0]['fstype'] not in allowed:
        raise ExportError('Staging requires local ext4/XFS; exports support ext4/XFS/CIFS/NFS.')
    return mounts[0]


def validate_policy(value):
    import pyrage
    result = dict(enabled=value.get('enabled') is True, hour=str(value.get('hour', '02:00')),
                  recipient=str(value.get('recipient', '')).strip(), retention=value.get('retention', 'count'),
                  keep=int(value.get('keep', 7)), space_rollover=value.get('space_rollover') is True,
                  reserve_gib=float(value.get('reserve_gib', 10)), reserve_percent=float(value.get('reserve_percent', 10)))
    if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', result['hour']):
        raise ExportError('Use a UTC schedule in HH:MM format.')
    if result['retention'] not in {'count', 'age', 'manual'} or not 1 <= result['keep'] <= 36500:
        raise ExportError('Choose count, age or manual retention and a positive limit.')
    if (not math.isfinite(result['reserve_gib']) or not math.isfinite(result['reserve_percent'])
            or result['reserve_gib'] < 1 or not 1 <= result['reserve_percent'] <= 90):
        raise ExportError('Reserve at least 1 GiB and 1-90 percent of filesystem capacity.')
    try:
        pyrage.x25519.Recipient.from_str(result['recipient'])
    except Exception:
        raise ExportError('Supply a valid age X25519 public recipient, not a private identity.') from None
    return result


def packages(root, installation):
    pattern = re.compile(r'backup-' + re.escape(installation) + r'-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{32}\.tar\.age')
    entries = []
    for path in Path(root).iterdir():
        if pattern.fullmatch(path.name):
            try:
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    entries.append(path)
            except FileNotFoundError:
                pass  # Customer sweep removed it.
    return sorted(entries, key=lambda path: path.name)


def reserve(root, policy):
    usage = shutil.disk_usage(root)
    return max(int(policy['reserve_gib'] * GIB), int(usage.total * policy['reserve_percent'] / 100))


def require_space(root, policy, required=0):
    if shutil.disk_usage(root).free < reserve(root, policy) + required:
        raise ExportError('Insufficient local backup space. Free capacity or adjust rollover policy.')


def rollover(root, installation, policy, *, required=0, now=None):
    now = now or datetime.now(timezone.utc)
    entries = packages(root, installation)
    # Never remove the newest complete local package, including before a new job.
    candidates = entries[:-1]
    for path in candidates:
        current = packages(root, installation)
        if not current or path == current[-1] or path not in current:
            continue
        expired = policy['retention'] == 'count' and len(current) > policy['keep']
        if policy['retention'] == 'age':
            stamp = path.name.removeprefix('backup-' + installation + '-').split('-')[0]
            expired = datetime.strptime(stamp, '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc) < now - timedelta(days=policy['keep'])
        pressure = (policy['space_rollover'] and
                    shutil.disk_usage(root).free < reserve(root, policy) + required)
        if expired or pressure:
            # Re-check after enumeration; never follow replacement links.
            try:
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    path.unlink()
            except FileNotFoundError:
                pass
    require_space(root, policy, required)


def due(policy, last_attempt, now):
    """Return whether a UTC daily run is due after the most recent attempted backup."""
    hour, minute = map(int, policy['hour'].split(':'))
    scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if scheduled > now:
        scheduled -= timedelta(days=1)
    return not last_attempt or datetime.fromisoformat(last_attempt) < scheduled
