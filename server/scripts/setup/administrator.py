# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Create the initial standalone administrator as part of normal server setup."""
import getpass
import json
import re
import sys
from email.utils import parseaddr


def ensure_administrator(docker, config, *, unattended=False, read=None, password=None):
    read = read or input
    password = password or getpass.getpass
    containers = docker.run('ps', '--filter', 'label=com.docker.swarm.service.name=' + config['stack'] + '_console',
                            '--filter', 'status=running', '--format', '{{.ID}}').split()
    if len(containers) != 1:
        raise ValueError('Cannot locate one running Console container. Rerun setup on its Docker node after services are ready.')

    def exchange(action, values=None):
        try:
            result = json.loads(docker.run('exec', '-i', containers[0], '/usr/local/bin/rokorag-secret-entrypoint',
                '/app/.venv/bin/python', '-m',
                'console.services.identity_install', action,
                input=json.dumps(values) if values is not None else ''))
            status = result['status']
        except (ValueError, KeyError, TypeError):
            raise ValueError('Unable to verify administrator setup. Check Keycloak and database availability, then rerun setup.') from None
        if status == 'identity_lookup_failed':
            raise ValueError('Setup could not check Keycloak users and federation settings. Check Keycloak availability and setup credentials, then rerun setup. No recovery account was created.')
        if status == 'recovery_account_missing':
            raise ValueError('The pending recovery account is missing, but other users now exist. Review those accounts in Keycloak before continuing recovery.')
        if not isinstance(status, str) or status not in {'required', 'local_recovery_required', 'complete', 'awaiting_login_verification', 'federation_repair_required',
                                                       'identity_admin_selection_required', 'identity_admin_candidate'}:
            raise ValueError('Administrator setup could not finish. Check Keycloak availability and the account details, then rerun setup. Existing passwords were not reset.')
        return result

    state = exchange('status')
    if state['status'] == 'federation_repair_required':
        raise ValueError('Federation is configured. Restore access through your identity provider and rerun setup; setup will not create a local replacement account.')
    if state['status'] == 'identity_admin_selection_required':
        if unattended or (read is input and not sys.stdin.isatty()):
            raise ValueError('Identity administration needs a one-time account selection. Rerun setup interactively without --yes.')
        print('Choose the initial administrator to receive Identity, Pipeline, and Folder/Indexing administration. '
              'This assigns all three roles to the same account; it does not create another login.', flush=True)
        candidate = exchange('select-identity-administrator', {'username': read('Initial administrator username: ').strip()})
        if candidate['status'] != 'identity_admin_candidate':
            raise ValueError('Unable to verify the selected Identity administrator.')
        account = candidate['account']
        # Strip terminal controls from account display fields.
        display = lambda value: ''.join(c for c in str(value) if c.isprintable())
        print(f"Selected: {display(account['username'])} ({display(account['email'])}), account ID {display(account['id'])}", flush=True)
        if read('Grant this account all three administration roles? Type yes: ').strip().lower() != 'yes':
            raise ValueError('Identity administrator selection cancelled; no role was granted. Rerun setup when ready.')
        state = exchange('grant-identity-administrator', {'subject': account['id']})
        if state['status'] not in {'complete', 'awaiting_login_verification'}:
            raise ValueError('Identity administration setup is incomplete. Rerun setup.')
        print('Identity administration granted. Sign out of Console and sign in again to refresh its navigation.', flush=True)
    if state['status'] in {'complete', 'awaiting_login_verification'}:
        print('Administrator sign-in is already configured. Existing accounts and passwords are unchanged.', flush=True)
        return
    if state.get('identity_mode') not in {None, 'local', 'no_auth'}:
        raise ValueError('An organizational sign-in configuration needs repair. Repair it in Keycloak; setup will not replace it with a standalone account.')
    if unattended or (read is input and not sys.stdin.isatty()):
        raise ValueError('Initial administrator account required. Rerun server setup interactively without --yes.')
    if state['status'] == 'local_recovery_required':
        print('No users remain in the RokoRAG realm and federation is not configured. Create a replacement administrator.', flush=True)
    print('Create the initial RokoRAG administrator account with all three administration roles. '
          'This is one Keycloak login; no federation is required.', flush=True)
    while True:
        username = read('Administrator username: ').strip()
        email = read('Administrator email: ').strip()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{2,63}', username):
            print('Use a username of 3-64 letters, numbers, dots, dashes or underscores.')
            continue
        if parseaddr(email)[1] != email or '@' not in email:
            print('Enter a valid email address.')
            continue
        break
    print("Choose a temporary administrator password of at least 14 characters. You'll be asked to change it on your first login.", flush=True)
    while True:
        secret = password('Temporary administrator password: ')
        confirmation = password('Confirm temporary administrator password: ')
        if secret != confirmation:
            print('Passwords do not match. Please enter them again.')
        elif len(secret) < 14:
            print('Use at least 14 characters.')
        else:
            break
    values = {'username': username, 'email': email, 'password': secret}
    try:
        result = exchange('create', values)
    finally:
        values.clear()
        secret = confirmation = ''
    if result['status'] not in {'complete', 'awaiting_login_verification'}:
        raise ValueError('Administrator setup is incomplete. Rerun setup after correcting the identity configuration.')
    print('Administrator account is ready. Sign in at ' + config['settings']['CONSOLE_PUBLIC_URL'], flush=True)
    print('Keycloak will guide you through the existing password-change and authenticator-app MFA requirements.', flush=True)
