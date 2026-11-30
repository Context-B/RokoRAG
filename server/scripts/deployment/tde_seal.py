"""Seal the TDE recovery member shared by Windows and Linux export workers.
seal accepts keyring bytes and an age recipient and returns ciphertext and manifest metadata in memory.
"""
import hashlib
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


def seal(key, recipient):
    """Return age ciphertext and manifest fields for the exact in-memory database keyring."""
    import pyrage
    if not isinstance(key, bytes) or not 1 <= len(key) <= MAX_KEY:
        raise ValueError('Invalid recovery keyring size.')
    ciphertext = pyrage.encrypt(key, [pyrage.x25519.Recipient.from_str(recipient)])
    metadata = dict(version=1, keyring_member=MEMBER, sha256=hashlib.sha256(key).hexdigest(),
                    instructions=INSTRUCTIONS)
    return ciphertext, metadata
