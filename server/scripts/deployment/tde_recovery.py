"""Backup-bound TDE recovery material; raw keyrings stay in memory or noswap tmpfs."""
import hashlib
import hmac
import os
from pathlib import Path
import stat

from scripts.deployment import tde
from scripts.deployment.encryption_keys import EncryptionKeys
from rokorag.native.v1.encryption_key_pb2 import DATABASE_TDE_KEYRING

MEMBER = 'recovery/tde.keyring.age'
MAX_KEY = 2560
MAX_CIPHERTEXT = 16384
INSTRUCTIONS = (
    'Decrypt the backup and recovery/tde.keyring.age with the same age private key. '
    'Keep the raw keyring only in protected memory or a private noswap tmpfs. '
    'Use the recorded PostgreSQL image and installation identity. '
    'This preserves database keys, not installation settings or Native pairing; '
    'replacement-installation recovery is not yet supported.'
)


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


def seal(key, recipient):
    import pyrage
    if not isinstance(key, bytes) or not 1 <= len(key) <= MAX_KEY:
        raise ValueError('Invalid recovery keyring size.')
    ciphertext = pyrage.encrypt(key, [pyrage.x25519.Recipient.from_str(recipient)])
    metadata = dict(version=1, keyring_member=MEMBER, sha256=hashlib.sha256(key).hexdigest(),
                    instructions=INSTRUCTIONS)
    return ciphertext, metadata


def validate_manifest(manifest):
    """Accept legacy database-only exports and the explicit recovery extension."""
    metadata, files = manifest.get('metadata', {}), manifest.get('files', {})
    if metadata.get('backup_type') != 'full':
        raise ValueError('Expected a full database export.')
    recovery = metadata.get('tde_recovery')
    if recovery is None and set(files) == {'database.tar'}:
        return False
    if (not isinstance(recovery, dict) or recovery.get('version') != 1
            or recovery.get('keyring_member') != MEMBER
            or set(files) != {'database.tar', MEMBER}
            or not isinstance(recovery.get('sha256'), str)
            or len(recovery['sha256']) != 64
            or any(c not in '0123456789abcdef' for c in recovery['sha256'])):
        raise ValueError('Unsupported or incomplete TDE recovery material.')
    if not 1 <= files[MEMBER].get('size', 0) <= MAX_CIPHERTEXT:
        raise ValueError('Invalid encrypted recovery keyring size.')
    return True


def decrypt(files, manifest, identity):
    """Return a verified keyring in memory; never write plaintext recovery keys."""
    import pyrage
    if not validate_manifest(manifest):
        raise ValueError('Legacy backup requires its separately retained TDE keyring.')
    with (Path(files) / MEMBER).open('rb') as stream:
        ciphertext = stream.read(MAX_CIPHERTEXT + 1)
    if len(ciphertext) > MAX_CIPHERTEXT:
        raise ValueError('Invalid encrypted recovery keyring size.')
    try:
        key = pyrage.decrypt(ciphertext, [pyrage.x25519.Identity.from_str(identity)])
    except Exception:
        raise ValueError('TDE recovery material could not be decrypted or is damaged.') from None
    if (not 1 <= len(key) <= MAX_KEY or not hmac.compare_digest(
            hashlib.sha256(key).hexdigest(), manifest['metadata']['tde_recovery']['sha256'])):
        raise ValueError('TDE recovery keyring failed its integrity check.')
    return key
