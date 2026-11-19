"""Personal identity authorizes a grant; it does not choose a Windows identity."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from console.services.oidc_auth_service import OidcAuthError, Principal, VerifiedLogin
from console.services.personal_authorization import APPROVAL_ROLE, PersonalAuthorization, PersonalGrant


@pytest.mark.parametrize('purpose,fresh', [('connector', True), ('document', False)])
def test_connector_requires_fresh_login_but_document_reuses_keycloak_session(purpose, fresh):
    """
    GIVEN personal authorization with the supplied purpose, fresh cases.
    WHEN service.begin() runs.
    THEN connector requires fresh login but document reuses Keycloak session.
    """
    oidc = Mock(repository=SimpleNamespace(pending_grant=None))
    grant = PersonalGrant(purpose, 'claude', 'pending-native-request', '/d/document')
    service = PersonalAuthorization(oidc, Mock())
    service.begin(grant)
    assert oidc.repository.pending_grant == grant
    oidc.begin_login.assert_called_once_with('/d/document', require_fresh=fresh, required_role=APPROVAL_ROLE)


def test_authority_can_approve_another_persons_client_without_a_console_session():
    """
    GIVEN the personal authorization case configured with grant and principal.
    WHEN PersonalAuthorization(oidc, complete).finish() runs.
    THEN result equals grant and complete receives the expected call.
    """
    grant = PersonalGrant('connector', 'openai', 'pending-native-request', '/oauth/authorize')
    principal = Principal('approving-person', 'approver', None, frozenset({APPROVAL_ROLE}))
    oidc = Mock(repository=SimpleNamespace(grant=grant))
    oidc.verify_login.return_value = VerifiedLogin(principal, grant.return_to)
    complete = Mock()
    result = PersonalAuthorization(oidc, complete).finish('browser-cookie', 'state', 'authorization-code')
    assert result == grant
    complete.assert_called_once_with(grant, principal)
    oidc.complete_login.assert_not_called()


@pytest.mark.parametrize('roles', [frozenset(), frozenset({'rokorag-pipeline-admin'})])
def test_only_designated_approval_authority_can_complete_a_grant(roles):
    """
    GIVEN personal authorization with the supplied roles cases.
    WHEN pytest.raises() runs.
    THEN OidcAuthError is raised and complete receives no calls.
    """
    oidc = Mock(repository=SimpleNamespace(grant=PersonalGrant('connector', 'direct', 'pending', '/')))
    oidc.verify_login.return_value = VerifiedLogin(Principal('user', 'user', None, roles), '/')
    complete = Mock()
    with pytest.raises(OidcAuthError):
        PersonalAuthorization(oidc, complete).finish('cookie', 'state', 'code')
    complete.assert_not_called()


@pytest.mark.parametrize('values', [('', 'state', 'code'), ('cookie', '', 'code'), ('cookie', 'state', '')])
def test_missing_browser_transaction_cannot_approve(values):
    """
    GIVEN personal authorization with the supplied values cases.
    WHEN pytest.raises() runs.
    THEN missing browser transaction cannot approve.
    """
    oidc, complete = Mock(), Mock()
    with pytest.raises(OidcAuthError):
        PersonalAuthorization(oidc, complete).finish(*values)
    oidc.verify_login.assert_not_called()
    complete.assert_not_called()


def test_invalid_or_replayed_login_cannot_complete_native_request():
    """
    GIVEN the personal authorization fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN invalid or replayed login cannot complete native request.
    """
    oidc, complete = Mock(), Mock()
    oidc.verify_login.side_effect = OidcAuthError('Invalid, expired, or already used')
    with pytest.raises(OidcAuthError):
        PersonalAuthorization(oidc, complete).finish('cookie', 'state', 'code')
    complete.assert_not_called()


def test_login_cannot_complete_a_different_pending_grant():
    """
    GIVEN the personal authorization case configured with grant and OIDC.
    WHEN pytest.raises() runs.
    THEN login cannot complete a different pending grant.
    """
    grant = PersonalGrant('connector', 'claude', 'pending', '/oauth/authorize?approval=one')
    oidc = Mock(repository=SimpleNamespace(grant=grant))
    oidc.verify_login.return_value = VerifiedLogin(
        Principal('user', 'user', None, frozenset({APPROVAL_ROLE})), '/oauth/authorize?approval=two')
    complete = Mock()
    with pytest.raises(OidcAuthError):
        PersonalAuthorization(oidc, complete).finish('cookie', 'state', 'code')
    complete.assert_not_called()
