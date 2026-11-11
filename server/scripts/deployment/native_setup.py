"""Interactive Native connection recovery, before application images are loaded."""
import json
import sys

from deployment.swarm import native_credentials
from shared.native_enrollment import EnrollmentError, replace_controller
from .native_compatibility import check_remote


class NativeSetup:
    def __init__(self, workflow):
        self.workflow = workflow
        self.interactive = not workflow.request.yes and sys.stdin.isatty()

    def choose(self):
        """Return an action without changing credentials merely by opening Setup."""
        config = self.workflow.choices.config
        directory = native_credentials.identity_directory(config)
        metadata = directory / 'identity.json'
        identity = json.loads(metadata.read_text()) if metadata.exists() else {}
        print('\nNative server: ' + identity.get('endpoint', 'Not configured'), flush=True)
        if identity:
            state = 'Pending enrollment' if identity.get('pending') else 'Saved - not yet verified'
        else:
            state = 'Not configured'
        print('Pairing: ' + state, flush=True)
        print('1. Verify connection / retry\n2. Change Native hostname/IP\n'
              '3. Enter a new pairing code\n4. Stop setup', flush=True)
        while True:
            choice = input('Choose [1]: ').strip() or '1'
            if choice in {'1', '2', '3', '4'}:
                return choice
            print('Enter 1, 2, 3 or 4.', flush=True)

    def apply(self, choice):
        config = self.workflow.choices.config
        if choice == '2':
            print('Enter the Windows Native hostname or IP reachable from Docker. '
                  'The existing pairing will be retained.', flush=True)
            address = input('Native hostname/IP or HTTPS address (blank to go back): ').strip()
            if not address:
                return False
            if any(character.isspace() for character in address):
                raise EnrollmentError('The Native address cannot contain spaces. Paste only the hostname/IP or HTTPS address.')
            if '://' not in address:
                # Accept bare IPv6 as well as a hostname or IPv4 address.
                host = '[' + address + ']' if address.count(':') > 1 and not address.startswith('[') else address
                address = 'https://' + host
                from urllib.parse import urlsplit
                try:
                    if urlsplit(address).port is None:
                        address += ':7446'
                except ValueError:
                    raise EnrollmentError('Enter a valid hostname/IP and port.') from None
            from shared.native_enrollment import endpoint
            try:
                endpoint(address).port
            except ValueError:
                raise EnrollmentError('Enter a valid HTTPS Native address without a path, credentials or query.') from None
            directory = native_credentials.identity_directory(config)
            if not (directory / 'identity.json').exists():
                raise EnrollmentError('No saved pairing. Choose Enter a new pairing code first.')
            native_credentials.change_endpoint(config, address)
        elif choice == '3':
            print('Replacing the pairing changes this application’s Native credentials. '
                  'Application data and watched folders are preserved.\n'
                  'Create a new code on Windows Native, authorizing replacement if requested.', flush=True)
            if input('Replace the saved pairing? Type Y to continue: ').strip().upper() != 'Y':
                return False
            replace_controller(native_credentials.identity_directory(config),
                               compatibility=lambda identity: check_remote(self.workflow.ops.ROOT, identity))
        return True

    def run(self, action, *, offer_choices=False, endpoint=None):
        """Retry only the Native steps; keep earlier setup work and saved identity."""
        choose = offer_choices and self.interactive
        while True:
            try:
                if choose:
                    choice = self.choose()
                    if choice == '4':
                        print('Setup stopped. Saved settings are retained.', flush=True)
                        return False
                    if not self.apply(choice):
                        continue
                if endpoint:
                    address, endpoint = endpoint, None
                    native_credentials.change_endpoint(self.workflow.choices.config, address.strip())
                action()
                return True
            except EnrollmentError as error:
                if not self.interactive:
                    raise
                print(f'\nNative connection check failed: {error}\n'
                      'Change the address for DNS/routing problems. For rejected credentials or a replaced '
                      'Native identity, enter a new pairing code. You can also fix Native/firewall settings and retry.', flush=True)
                choose = True
