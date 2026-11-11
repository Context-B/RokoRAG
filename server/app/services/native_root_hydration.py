# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Push PostgreSQL-owned roots through a caller's authenticated storage transport."""
from collections.abc import Callable


class NativeRootHydrationError(RuntimeError):
    """The Agent did not acknowledge the desired root configuration."""


def hydrate_native_roots(
    load_snapshot: Callable[[], dict],
    exchange: Callable[..., object],
) -> dict:
    """Exchange uses storage-relative paths and returns decoded JSON.

    Callers retain ownership of database sessions, authentication, and transport
    errors. In particular, pairing can load uncommitted roots on its own session.
    """
    desired = load_snapshot()
    result = exchange('PUT', '/configuration', desired, limit=1024 * 1024)
    if (not isinstance(result, dict) or
            result.get('configurationRevision') != desired['configurationRevision'] or
            not isinstance(result.get('sources'), list)):
        raise NativeRootHydrationError('The Native Agent did not accept the watched-root configuration.')
    return result
