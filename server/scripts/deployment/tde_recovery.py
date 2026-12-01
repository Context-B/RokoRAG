"""Backup-bound TDE recovery material; raw keyrings stay in memory or noswap tmpfs."""
import hmac
import os
import stat


from scripts.deployment import tde
from scripts.deployment.encryption_keys import EncryptionKeys
from rokorag.native.v1.encryption_key_pb2 import DATABASE_TDE_KEYRING
from scripts.deployment.tde_seal import MEMBER, MAX_KEY, MAX_CIPHERTEXT, INSTRUCTIONS, seal, validate_manifest, decrypt


def capture(docker, config, container, *, audit_context=None):
    """Check Native against the exact file bind-mounted into this PostgreSQL task."""
    root = tde.directory(config)
    tde.verify_mount(root)
    info = docker.inspect('container', container)
    if not info or not info['State']['Running'] or not any(
            m.get('Type') == 'bind' and m.get('Source') == str(root)
            and m.get('Destination') == tde.KEY_DIRECTORY and m.get('RW') is False
            for m in info['Mounts']):
        raise ValueError('PostgreSQL TDE key mount does not match this installation.')
    path = root / 'tde.keyring'
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != tde.PG_UID
                or before.st_mode & 0o077 or not 1 <= before.st_size <= MAX_KEY):
            raise ValueError('Invalid runtime TDE keyring permissions or size.')
        key = stream.read(MAX_KEY + 1)
        after = os.fstat(stream.fileno())
    stamp = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)
    if stamp(before) != stamp(after) or stamp(after) != stamp(path.stat()):
        raise ValueError('Runtime TDE keyring changed while being read.')
    mounted = docker.run('exec', '--user', 'postgres', container, 'stat', '-c', '%d:%i',
                         tde.KEY_DIRECTORY + '/tde.keyring').strip()
    if mounted != f'{after.st_dev}:{after.st_ino}':
        raise ValueError('PostgreSQL sees a different TDE keyring mount.')
    native = EncryptionKeys(config, config['tde']['installation_id'], audit_context=audit_context).resolve(DATABASE_TDE_KEYRING)
    if not hmac.compare_digest(key, native):
        raise ValueError('Native and PostgreSQL TDE keyrings disagree; backup refused.')
    return key, stamp(after)
