"""Resolve legacy gateway setting names at config and deployment boundaries.

The helpers copy mappings and read process environment values without
modifying the environment or the caller's settings.
"""
import os


def canonical_settings(values):
    """Return a copy with legacy gateway keys folded into their canonical names.

    Explicit canonical values win, including empty values and secret references.
    """
    result = dict(values)
    for key in values:
        if key.startswith('LITELLM_'):
            result.setdefault('BIFROST_' + key.removeprefix('LITELLM_'), result.pop(key))
    return result


def environment_value(name, default='', environment=None):
    """Read a canonical BIFROST_* value, falling back to its old environment key."""
    environment = os.environ if environment is None else environment
    return environment.get(name, environment.get('LITELLM_' + name.removeprefix('BIFROST_'), default))
