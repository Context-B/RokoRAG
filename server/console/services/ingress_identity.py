"""Reconcile only RokoRAG client URLs after an administrator changes ingress."""
from console.services.identity_bootstrap_service import IdentityBootstrapService
import json
import os
import sys
from urllib.request import urlopen


def main():
    stage = 'credentials'
    try:
        service = IdentityBootstrapService.from_environment()
        stage = 'identity_state'
        state = service.get_state()
        if state.setup_required or state.identity_mode == 'no_auth':
            return {'status': 'skipped'}
        stage = 'client_configuration'
        service.keycloak.provision_base_realm(
            service.console_public_url, service.console_client_secret,
            service.gateway_public_url, service.gateway_client_secret)
        stage = 'discovery'
        # The container must trust and resolve the same origin browsers use.
        from shared.public_urls import from_environment, child_url
        issuer = child_url(from_environment('KEYCLOAK_PUBLIC_URL'), 'realms/rokorag')
        with urlopen(issuer + '/.well-known/openid-configuration', timeout=15) as response:
            discovery = json.load(response)
        stage = 'issuer'
        if discovery.get('issuer') != issuer:
            raise ValueError('Unexpected public issuer.')
        return {'status': 'ok'}
    except Exception:
        # Exceptions can contain connection strings, credentials or response
        # bodies. Return only a fixed stage identifier, never exception text.
        return {'status': 'error', 'stage': stage}


if __name__ == '__main__':
    result = main()
    print(json.dumps(result))
    sys.exit(1 if result['status'] == 'error' else 0)
