"""Collect and validate HTTPS credentials before deployment exposes web services."""
import base64
import getpass
import json
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

from shared.ingress import public_urls, validate
from scripts.deployment.ingress_manager import Manager
from scripts.deployment.ingress_certificates import import_certificate
from scripts.setup.public_urls import validate_host


def check_saved(manager, profile):
    profile = validate(profile)
    if profile.get('staging'):
        raise ValueError('A staging certificate cannot activate application HTTPS.')
    if profile['mode'] == 'acme':
        chain, key = manager.acme_certificate(profile)
        import_certificate(profile['hostname'], chain, key)
    else:
        root = manager.root / 'certificates' / profile['revision']
        import_certificate(profile['hostname'], (root / 'chain.pem').read_bytes(), (root / 'key.pem').read_bytes(),
                           trust=(root / 'ca.pem').read_bytes() if (root / 'ca.pem').exists() else b'')
    socket.getaddrinfo(profile['hostname'], 443)


def prepare(settings, *, unattended=False, prompt=input, secret=getpass.getpass):
    """Caller holds the installation lock; do not call the service and relock it."""
    from scripts.deployment import docker_operations as ops
    manager = Manager(settings)
    document = json.loads(Path(settings).read_text(encoding='utf-8-sig'))
    current = document.get('ingress')
    def keep_current():
        try:
            check_saved(manager, current)
        except (OSError, ValueError) as error:
            raise ValueError('Saved HTTPS configuration needs repair. Rerun setup and choose to change HTTPS/SSL settings. ' + str(error)) from None
        manager.activate_files(current)
    interactive = not unattended and (sys.stdin.isatty() or prompt is not input)
    if current:
        state = manager.status()
        print(f"Saved HTTPS: {current['hostname']} ({current['mode']}); expires: {(state.get('certificate') or {}).get('expires', 'unavailable')}")
        change = prompt('Change HTTPS/SSL settings? [y/N]: ').strip().lower() if interactive else ''
        if change not in ('y', 'yes'):
            keep_current()
            return
    if not interactive:
        raise ValueError('HTTPS configuration is required. Run server setup interactively before unattended deployment.')
    default_host = (current or {}).get('hostname') or urlsplit(document['settings']['CONSOLE_PUBLIC_URL']).hostname or ''
    print('The hostname must resolve from browsers, the Docker host, and containers.')
    hostname = validate_host(prompt(f'Public hostname or IP address [{default_host}]: ').strip() or default_host)
    print('How should RokoRAG obtain its HTTPS certificate?\n  1) ACME\n  2) Provide my own certificate\n  3) Generate a certificate for me (non-production)')
    if current:
        print('  C) Cancel - keep current HTTPS configuration')
    while True:
        selection = prompt('Selection: ').strip()
        if current and selection.lower() == 'c':
            keep_current()
            print('HTTPS changes cancelled. Keeping the current HTTPS configuration.')
            return
        if selection in ('1', '2', '3'):
            break
        print('Choose 1, 2, 3, or C to cancel.' if current else 'Choose 1, 2, or 3.')
    profile = dict(version=1, hostname=hostname, mode={'1': 'acme', '2': 'manual', '3': 'generated'}[selection], staging=False)
    payload = {'profile': profile}
    def upload(label, optional=False):
        value = prompt(label).strip()
        if not value and optional:
            return ''
        return base64.b64encode(Path(value).expanduser().read_bytes()).decode()
    if selection == '1':
        profile['email'] = prompt('ACME account email: ').strip()
        while True:
            method = prompt('Validation: 1) HTTP (public port 80) 2) Cloudflare DNS [1]: ').strip() or '1'
            if method in ('1', '2'):
                break
        profile['challenge'] = 'http' if method == '1' else 'cloudflare'
        if method == '2':
            payload['dns_token'] = base64.b64encode(secret('Cloudflare DNS API token: ').strip().encode()).decode()
    elif selection == '2':
        while True:
            kind = prompt('Certificate format: 1) PEM chain and key 2) PFX [1]: ').strip() or '1'
            if kind in ('1', '2'):
                break
        payload['format'] = 'pfx' if kind == '2' else 'pem'
        payload['certificate'] = upload('PFX file: ' if kind == '2' else 'PEM full certificate chain file: ')
        if kind == '1':
            payload['key'] = upload('PEM private key file: ')
        payload['password'] = secret('Certificate/key password (Enter if none): ')
        payload['trust'] = upload('CA trust bundle file (Enter if publicly trusted): ', optional=True)
    else:
        while True:
            try:
                profile['validity_days'] = int(prompt('Certificate validity in days [365]: ').strip() or '365')
                validate(profile)
                break
            except ValueError:
                print('Enter a whole number of days between 1 and 36500.')
        previous = manager.document('local-ca', {})
        ca = manager.root / 'local-ca' / previous.get('revision', 'none') / 'ca.pem'
        if ca.exists():
            import datetime
            from cryptography import x509
            expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=profile['validity_days'])
            if x509.load_pem_x509_certificate(ca.read_bytes()).not_valid_after_utc <= expires:
                print('The local CA cannot cover this lifetime. Replacing it requires installing the new CA certificate on client machines.')
                if prompt('Replace the local CA? [y/N]: ').strip().lower() not in ('y', 'yes'):
                    raise ValueError('CA replacement cancelled. Existing HTTPS settings are unchanged.')
                payload['replace_ca'] = True
    manager.configure(payload)
    print('Validating HTTPS certificate and hostname before deployment...')
    manager.validate_pending()
    chosen = manager.document('validated')
    if chosen.get('staging'):
        raise ValueError('A staging certificate cannot be activated.')
    if current:
        manager.save('previous', current)
    # No application service has been deployed yet. Configure HTTPS for the
    # normal workflow rather than calling apply(), which requires a live stack.
    manager.activate_files(chosen)
    document['ingress'] = chosen
    document['insecure_local_development'] = False
    document['settings'].update(public_urls(chosen))
    document['settings']['OAUTH2_PROXY_COOKIE_SECURE'] = 'true'
    document['settings']['OAUTH2_PROXY_WHITELIST_DOMAINS'] = hostname
    ops.write_json(settings, document)
    manager.save('setup-identity', {'pending': manager.document('setup-identity', {}).get('pending', False) or not current or current['hostname'] != hostname})
    if selection == '3':
        print(f"Install this public CA certificate as trusted on client machines: {manager.root / 'local-ca.pem'}")
        print('Copy only the public certificate. Private keys stay on the server. Replace the server certificate before it expires through HTTPS settings.')
    print('Console address after deployment: ' + public_urls(chosen)['CONSOLE_PUBLIC_URL'])
