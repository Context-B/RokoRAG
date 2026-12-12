"""Map Keycloak roles to Console routes without external I/O.

Use has_role for individual checks and console_access_allowed for HTTP requests.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

IDENTITY_ADMIN_ROLE = 'rokorag-identity-admin'
PIPELINE_ADMIN_ROLE = 'rokorag-pipeline-admin'
INDEXING_ADMIN_ROLE = 'rokorag-indexing-admin'
APPLICATION_ROLES = frozenset({IDENTITY_ADMIN_ROLE, PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE})
API_AUDIENCE = 'rokorag-api'
AUTHORIZATION_MAX_AGE = 60


def has_role(principal, role: str) -> bool:
    return principal is not None and role in principal.roles


def console_route_roles(method: str, path: str) -> tuple[str, ...] | None:
    """Return any-of required roles, an empty tuple for signed-in access, or None for unmapped routes."""
    if method == 'GET' and path.startswith('/admin/first-index/progress/'):
        return (PIPELINE_ADMIN_ROLE,)
    if path == '/admin/first-index' and method in ('GET', 'POST'):
        return PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE
    if (method, path) in {('GET', '/'), ('GET', '/auth/logout'), ('POST', '/auth/logout'),
                         ('GET', '/services/signoz'), ('GET', '/admin/native-agent'),
                         ('POST', '/admin/native-agent/test')}:
        return ()
    for roots, role in (
        (('/admin/ai', '/admin/chat-clients', '/admin/https', '/services/backups', '/services/bifrost',
          '/services/litellm'), PIPELINE_ADMIN_ROLE),
        (('/admin/folders', '/admin/storage-sources', '/admin/indexing', '/admin/index-diagnostics'), INDEXING_ADMIN_ROLE),
    ):
        if any(path == root or path.startswith(root + '/') for root in roots):
            return (role,)
    return None

def console_access_allowed(principal, method: str, path: str) -> bool:
    """Decide admission from the same route requirements reported on access denial."""
    roles = console_route_roles(method, path)
    return principal is not None and roles is not None and (not roles or any(has_role(principal, role) for role in roles))
