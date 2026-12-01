"""Seal the TDE recovery member shared by Windows and Linux export workers.
seal accepts keyring bytes and an age recipient and returns ciphertext and manifest metadata in memory.
"""
import hashlib
import hmac
from pathlib import Path
MEMBER = 'recovery/tde.keyring.age'
MAX_KEY = 2560
MAX_CIPHERTEXT = 16384
INSTRUCTIONS = (
    'Decrypt the backup and recovery/tde.keyring.age with the same age private key. '
    'Keep the raw keyring only in protected memory or a private noswap tmpfs. '
    'Use the recorded PostgreSQL image and installation identity. '
    'On Windows, Setup can recover application credentials from packages that include Windows recovery material. '
    'Configure Native pairing on the destination PC.'
)


def seal(key, recipient):
    """Return age ciphertext and manifest fields for the exact in-memory database keyring."""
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
