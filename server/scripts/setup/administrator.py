"""Guide operators through administrator setup and recovery for the deployed Console.

Call ensure_administrator for Swarm, configure_administrator with a maintenance
callback, or recovery_command for host repair. These flows prompt on the
terminal and can change identity accounts, secrets, and running Docker services.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
import getpass
import json
import re
import sys
from email.utils import parseaddr


def recovery_command(argv=None):
    """Host-authorized repair; offline fallback uses a disposable Swarm job."""
    import argparse
    import secrets
    import time
    from pathlib import Path
    from scripts.deployment import docker_operations as ops
    parser = argparse.ArgumentParser(description='Repair Advanced identity sign-in without a browser login.')
    parser.add_argument('--config', type=Path, default=ops.WSL_CONFIG if ops.WSL_CONFIG.exists() else ops.DEFAULT_CONFIG)
    parser.add_argument('--offline', action='store_true', help='Stop Keycloak temporarily and bootstrap temporary recovery access.')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--rotate', action='store_true', help='Rotate the host maintenance credential.')
    actions.add_argument('--revoke', action='store_true', help='Revoke host maintenance access; offline recovery restores it.')
    actions.add_argument('--status', action='store_true', help='Show lifecycle status without credentials.')
    actions.add_argument('--retire-pending', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    config = ops.load_configuration(args.config)
    docker = ops.Docker(config)
    from scripts.deployment.identity_maintenance import command, call
    action = next((name for name in ('rotate', 'revoke', 'status') if getattr(args, name)), None)
    if args.retire_pending:
        action = 'retire'
    if action:
        if action in {'rotate', 'revoke'} and input('Confirm identity maintenance ' + action + '? Type yes: ').strip() != 'yes':
            return 1
        command(docker, config, action, args.config)
        return 0
    if input('Repair Advanced identity sign-in' + (' with temporary sign-in downtime' if args.offline else '') + '? Type yes: ').strip() != 'yes':
        return 1
    if not args.offline:
        result = call(docker, config, 'recover-advanced')
        if result != {'status': 'advanced_repaired'}:
            raise ValueError('Identity repair failed; use offline host recovery.')
        print('Advanced identity sign-in repaired.')
        return 0
    service_name = config['stack'] + '_keycloak'
    recovery_id = 'rokorag-recovery-' + secrets.token_hex(8)
    recovery_secret = secrets.token_urlsafe(40)
    job = recovery_id + '-job'
    secret_name = recovery_id + '-secret'
    values = {}
    stopped = secret_created = job_created = False
    replicas = 1
    try:
        if args.offline:
            spec = json.loads(docker.run('service', 'inspect', service_name))[0]['Spec']
            replicas = spec['Mode']['Replicated']['Replicas']
            if replicas != 1:
                raise ValueError('Offline recovery supports the single-node, one-replica installation only.')
            task = spec['TaskTemplate']
            container = task['ContainerSpec']
            docker.run('service', 'scale', service_name + '=0')
            stopped = True
            for _ in range(90):
                tasks = docker.run('service', 'ps', service_name, '--format', '{{.CurrentState}}').splitlines()
                if not any(s.startswith(('Running', 'Starting')) for s in tasks):
                    break
                time.sleep(1)
            else:
                raise ValueError('Keycloak did not stop; recovery was not started.')
            docker.run('secret', 'create', secret_name, '-', input=recovery_secret)
            secret_created = True
            env = dict(item.split('=', 1) for item in container.get('Env', []))
            mapping = json.loads(env.get('ROKORAG_SECRET_ENV', '{}'))
            mapping['ROKORAG_RECOVERY_SECRET'] = '@@SECRET:' + secret_name + '@@'
            env['ROKORAG_SECRET_ENV'] = json.dumps(mapping)
            command = ['service', 'create', '--name', job, '--restart-condition', 'none',
                       '--entrypoint', '/usr/local/bin/rokorag-secret-entrypoint']
            for key, value in env.items():
                command += ['--env', key + '=' + value]
            for network in task.get('Networks', []):
                command += ['--network', network['Target']]
            for secret in container.get('Secrets', []):
                file = secret['File']
                command += ['--secret', f"source={secret['SecretName']},target={file['Name']},uid={file['UID']},gid={file['GID']},mode={file['Mode']:o}"]
            command += ['--secret', secret_name, container['Image'], '/opt/keycloak/bin/kc.sh',
                        'bootstrap-admin', 'service', '--optimized', '--client-id', recovery_id,
                        '--client-secret:env', 'ROKORAG_RECOVERY_SECRET']
            docker.run(*command)
            job_created = True
            for _ in range(120):
                states = docker.run('service', 'ps', job, '--format', '{{.CurrentState}}').splitlines()
                if states and all(s.startswith('Complete') for s in states):
                    break
                if any(s.startswith(('Failed', 'Rejected')) for s in states):
                    raise ValueError('Temporary identity recovery job failed; no credentials were printed.')
                time.sleep(1)
            else:
                raise ValueError('Temporary identity recovery job timed out.')
            values = {'client_id': recovery_id, 'client_secret': recovery_secret}
            docker.run('service', 'scale', service_name + '=' + str(replicas))
            stopped = False
            ops.wait_services(docker, [service_name], 180)
        containers = docker.run('ps', '--filter', 'label=com.docker.swarm.service.name=' + config['stack'] + '_console',
                                '--filter', 'status=running', '--format', '{{.ID}}').split()
        if len(containers) != 1:
            raise ValueError('Run recovery on the Docker node with the Console container.')
        from scripts.deployment.identity_maintenance import recover
        result = recover(docker, config, values)
        if result != {'status': 'advanced_repaired'}:
            raise ValueError('Identity repair failed. If setup credentials are unavailable, retry with --offline. '
                             'A failed offline repair may leave temporary client ' + recovery_id + '; remove it after restoring access.')
        print('Advanced identity sign-in repaired. Existing human passwords and roles were preserved.')
        return 0
    finally:
        try:
            if job_created:
                docker.run('service', 'rm', job)
        finally:
            try:
                if stopped:
                    docker.run('service', 'scale', service_name + '=' + str(replicas))
            finally:
                if secret_created:
                    # Swarm service removal is asynchronous; its secret reference
                    # can briefly remain after the remove command returns.
                    for attempt in range(10):
                        try:
                            docker.run('secret', 'rm', secret_name)
                            break
                        except Exception:
                            if attempt == 9:
                                raise
                            time.sleep(1)


def ensure_administrator(docker, config, *, unattended=False, read=None, password=None):
    """Locate the Swarm Console and run the shared administrator setup conversation."""
    containers = docker.run('ps', '--filter', 'label=com.docker.swarm.service.name=' + config['stack'] + '_console',
                            '--filter', 'status=running', '--format', '{{.ID}}').split()
    if len(containers) != 1:
        raise ValueError('Cannot locate one running Console container. Rerun setup on its Docker node after services are ready.')

    from scripts.deployment.identity_maintenance import call
    return configure_administrator(config, lambda action, values: call(docker, config, action, values),
                                   unattended=unattended, read=read, password=password)


def configure_administrator(config, maintenance, *, unattended=False, read=None, password=None):
    """Guide the operator through first sign-in using the selected runtime's maintenance job.

    The callback exchanges action names and JSON objects. Existing identities and
    federation follow the same recovery and role-selection rules on either host.
    """
    if read is None:
        if not unattended:
            from scripts.deployment.restore_inputs import enable_line_editing
            enable_line_editing()
        read = input
    password = password or getpass.getpass

    def exchange(action, values=None):
        """Return a recognized account state or stop before modifying another identity."""
        try:
            result = maintenance(action, values)
            status = result['status']
        except (ValueError, KeyError, TypeError):
            raise ValueError('Unable to verify administrator setup. Check Keycloak and database availability, then rerun setup.') from None
        if status == 'identity_lookup_failed':
            raise ValueError('Setup could not check Keycloak users and federation settings. Check Keycloak availability and setup credentials, then rerun setup. No recovery account was created.')
        if status == 'recovery_account_missing':
            raise ValueError('The pending recovery account is missing, but other users now exist. Review those accounts in Keycloak before continuing recovery.')
        if not isinstance(status, str) or status not in {'required', 'local_recovery_required', 'complete', 'awaiting_login_verification', 'federation_repair_required',
                                                       'identity_admin_selection_required', 'identity_admin_candidate', 'instance_name'}:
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
    if state['status'] == 'required' and state.get('identity_mode') is None:
        if not exchange('instance-name').get('name'):
            while True:
                name = read('What name should identify this RokoRAG instance? (example: RokoRAG vm1) ').strip()
                if name and ':' not in name:
                    exchange('instance-name', {'name': name})
                    break
                print('Enter an instance name without a colon.')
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
