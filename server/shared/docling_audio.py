"""Share Docling's audio capability between the Console and conversion workers.

audio_available reads the deployment capability. audio_enabled reads the saved
pipeline choice from PostgreSQL when the service is available.
"""
import os

import psycopg

AUDIO_SETTING = "docling_transcribe_audio"


AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".m4a", ".aac", ".ogg", ".flac"})


def audio_available() -> bool:
    """Return whether setup enabled the transcription service, defaulting to disabled."""
    return os.environ.get("ROKORAG_AUDIO_ENABLED") == "true"


def effective_audio(saved: str | None) -> bool:
    """Resolve a saved setting text or deployment default, gated by service availability."""
    if saved not in (None, 'true', 'false'):
        raise ValueError('Invalid saved audio transcription setting.')
    return audio_available() and (saved or os.environ.get('ROKORAG_AUDIO_DEFAULT', 'true')) == 'true'


def audio_enabled() -> bool:
    """Read the effective pipeline choice, avoiding a database read on deployments without audio."""
    if not audio_available():
        return False
    with psycopg.connect(os.environ['DATABASE_URL']) as connection:
        row = connection.execute('SELECT setting_value FROM admin.settings WHERE setting_key=%s',
                                 (AUDIO_SETTING,)).fetchone()
    return effective_audio(row[0] if row else None)
