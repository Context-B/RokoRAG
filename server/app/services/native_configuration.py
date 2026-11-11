"""Push application-owned configuration over an authenticated role connection."""
import json
from shared.native_enrollment import EnrollmentError
from app.dataservices.native_root_configuration_service import NativeRootConfigurationService
from app.services.native_root_hydration import NativeRootHydrationError, hydrate_native_roots

def configure_chat(client, desired, suffix=''):
    desired = dict(desired)
    direct = desired.pop('direct', None)
    if direct is not None:
        configure_chat(client, direct, '/direct')
    claude = desired.pop('claude', None)
    if claude is not None:
        configure_chat(client, claude, '/claude')
    status, raw = client.exchange('PUT', '/controller/v1/storage-sources/chat' + suffix + '/configuration', desired)
    if status != 200:
        if suffix == '/direct' and status == 404:
            if desired.get('mode') == 'disabled':
                return
            raise EnrollmentError('DIRECT_MCP_REQUIRES_MATCHING_NATIVE_UPDATE')
        try:
            code = json.loads(raw).get('error')
        except (ValueError, TypeError, AttributeError):
            code = None
        if code == 'CHAT_CONTROLLER_CONFLICT':
            raise EnrollmentError('CHAT_CONTROLLER_CONFLICT: authorize replacement on Native and pair the intended controller.')
        raise EnrollmentError('CHAT_CONFIGURATION_HTTP_' + str(status))
    try:
        result = json.loads(raw)
        if (result.get('ready') is not True or any(result.get(key) != value for key, value in desired.items())
                or result.get('localClientId') != 'rokorag-api-test'):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise EnrollmentError('CHAT_CONFIGURATION_NOT_READY') from None


def hydrate_roots(connection, client) -> dict:
    def exchange(method, suffix, body, *, limit):
        status, raw = client.exchange(
            method, '/controller/v1/storage-sources' + suffix, body, limit=limit)
        if status != 200:
            raise EnrollmentError('ROOT_CONFIGURATION_HTTP_' + str(status))
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            raise EnrollmentError('ROOT_CONFIGURATION_RESPONSE_INVALID') from None

    try:
        return hydrate_native_roots(
            lambda: NativeRootConfigurationService.snapshot(connection), exchange)
    except NativeRootHydrationError:
        raise EnrollmentError('ROOT_CONFIGURATION_RESPONSE_INVALID') from None


