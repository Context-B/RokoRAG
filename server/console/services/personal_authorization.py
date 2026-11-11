"""Personal approval authority, independent of the effective Windows identity.

The caller supplies a provider-specific OIDC service and a protected Native
completion operation. Neither an OAuth subject nor a caller-supplied SID selects
the Windows account: Native retains the installation's configured account.
"""
from dataclasses import dataclass
from typing import Callable

from console.services.oidc_auth_service import LoginStart, OidcAuthError, OidcAuthService, Principal


APPROVAL_ROLE = 'rokorag-personal-approver'


@dataclass(frozen=True, slots=True)
class PersonalGrant:
    purpose: str
    provider: str
    pending: str
    return_to: str

    def __post_init__(self):
        if self.purpose not in {'connector', 'document'}:
            raise ValueError('Unknown authorization purpose.')
        if self.provider not in {'claude', 'openai', 'direct'}:
            raise ValueError('Unknown chat provider.')
        if not self.pending or len(self.pending) > 128:
            raise ValueError('Invalid pending authorization.')


class PersonalAuthorization:
    """Complete only a browser-bound, verified, single-use Personal exchange.

    The repository stores the grant alongside the OIDC transaction. Its
    consume_login implementation must consume both atomically and expose the
    consumed grant as ``grant``. Completion failures require a new login; they
    never fall back to approval using an unverified identity.
    """

    def __init__(self, oidc: OidcAuthService, complete: Callable[[PersonalGrant, Principal], None]):
        self.oidc = oidc
        self.complete = complete

    def begin(self, grant: PersonalGrant) -> LoginStart:
        self.oidc.repository.pending_grant = grant
        return self.oidc.begin_login(
            grant.return_to, require_fresh=grant.purpose == 'connector', required_role=APPROVAL_ROLE)

    def finish(self, cookie: str, state: str, code: str) -> PersonalGrant:
        if not cookie or not state or not code:
            raise OidcAuthError('The sign-in transaction is missing or expired. Start again.')
        verified = self.oidc.verify_login(cookie, state, code)
        grant = self.oidc.repository.grant
        if not isinstance(grant, PersonalGrant) or APPROVAL_ROLE not in verified.principal.roles:
            raise OidcAuthError('This account cannot authorize Personal access.')
        if verified.return_to != grant.return_to:
            raise OidcAuthError('The sign-in transaction does not match this authorization.')
        # No equality check against a chat-account subject is appropriate here.
        # In Personal, a verified approver may authorize another person's client.
        self.complete(grant, verified.principal)
        return grant
