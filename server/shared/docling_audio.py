"""Share Docling's audio capability between the Console and conversion workers.

AUDIO_EXTENSIONS identifies formats requiring transcription. audio_enabled()
reads the deployment flag from the process environment without modifying it.
"""
import os


AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".m4a", ".aac", ".ogg", ".flac"})


def audio_enabled() -> bool:
    """Return whether setup enabled the transcription service, defaulting to disabled."""
    return os.environ.get("ROKORAG_AUDIO_ENABLED") == "true"
