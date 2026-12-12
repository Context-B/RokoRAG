"""Handle authorization challenges for Console requests to protected backend APIs.

open_authorized opens an HTTP request and may refresh the same Console session
through PostgreSQL and OIDC before resubmitting it to backend authorization.
"""
from urllib.error import HTTPError

from console.services.oidc_auth_service import OidcAuthError, OidcAuthService, OidcUnavailableError
from shared.console_request_context import REVALIDATE_HEADER


def open_authorized(request, *, timeout, opener):
    """Return an open HTTP response, refreshing once on a pre-dispatch challenge.

    The opener accepts a urllib Request and timeout. An ordinary denial, missing
    session, or second challenge propagates without resubmitting the request.
    """
    try:
        return opener(request, timeout=timeout)
    except HTTPError as denied:
        session = request.get_header("X-rokorag-console-session")
        if denied.code != 403 or not session or not denied.headers or denied.headers.get(REVALIDATE_HEADER) != "1":
            raise
        try:
            principal = OidcAuthService.from_environment().authenticate(session)
        except OidcUnavailableError as error:
            denied.close()
            raise OSError("Console authorization is temporarily unavailable.") from error
        except OidcAuthError:
            principal = None
        if principal is None:
            raise
        denied.close()
    # The backend checks the refreshed roles and original CSRF token before dispatch.
    return opener(request, timeout=timeout)
