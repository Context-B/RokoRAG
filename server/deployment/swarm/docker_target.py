# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Explicit, persisted Docker target selection; WSL is Windows-only."""
import json
import subprocess
import sys
from scripts.deployment.workflow import ConsoleUI


def label(config):
    return ('WSL: ' + config['wsl_distribution'] if config.get('wsl_distribution')
            else 'context ' + config['docker_context'])


def wsl_connection_diagnostic(distribution, runtime_sid=None):
    """Read WSL inventory without starting or stopping a distribution."""
    def names(arguments):
        from scripts.setup.runtime_wsl import prefix
        result = subprocess.run(prefix(runtime_sid) + ['--list', *arguments, '--quiet'], capture_output=True, timeout=15 if runtime_sid else 5)
        if result.returncode:
            raise ValueError('WSL inventory failed')
        raw = result.stdout
        text = raw.decode('utf-16' if raw.startswith(b'\xff\xfe') else
                          'utf-16-le' if b'\x00' in raw else 'utf-8')
        return {name.strip().casefold() for name in text.splitlines() if name.strip()}

    if runtime_sid:
        return (f'WSL Docker under runtime account {runtime_sid} is unavailable. Check the '
                f'RokoRAG WSL Runtime task, its saved password and batch-logon rights. '
                'Use elevated setup for repair; running wsl.exe under the installing administrator targets a different account.')
    quoted = "'" + distribution.replace("'", "''") + "'"
    try:
        registered = names([])
        if distribution.casefold() not in registered:
            return f'WSL distribution {distribution} is not registered for this Windows account. Run wsl --list --verbose and check the saved target and Windows account.'
        running = names(['--running'])
        if distribution.casefold() not in running:
            return (f'WSL distribution {distribution} is stopped. '
                    f'Run wsl -d {quoted} to start it, then rerun the same installation command. '
                    'The reason it stopped is unknown.')
        return (f'WSL distribution {distribution} is running, but Docker did not respond successfully. '
                f'Check Docker with: wsl -d {quoted} --exec systemctl status docker --no-pager')
    except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
        return (f'Could not determine whether WSL distribution {distribution} is running. '
                'Run wsl --list --verbose in this Windows account.')


def ensure_connection(path, config):
    """Offer repair on Windows only; never change a target without selection."""
    if sys.platform != 'win32' or not sys.stdin.isatty():
        return config
    from scripts.deployment.docker_operations import Docker, DeploymentError
    try:
        Docker(config).run('info', '--format', '{{json .}}')
    except (OSError, ValueError, DeploymentError) as error:
        if config.get('wsl_runtime_sid'):
            raise DeploymentError('The selected runtime account Docker target is unavailable. Repair it with elevated setup; setup will not fall back to the administrator account.') from error
        if config.get('wsl_distribution'):
            print(str(error), flush=True)
        print('The saved Docker connection is unavailable. Select the engine for this installation.', flush=True)
        return configure(path)
    return config


def discover_wsl():
    if sys.platform != 'win32':
        return []
    from scripts.deployment.docker_operations import Docker, DeploymentError
    try:
        result = subprocess.run(['wsl.exe', '--list', '--running', '--quiet'],
                                capture_output=True, timeout=10)
        if result.returncode:
            return []
        raw = result.stdout
        names = raw.decode('utf-16' if raw.startswith(b'\xff\xfe') else
                           'utf-16-le' if b'\x00' in raw else 'utf-8').splitlines()
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return []
    targets = []
    for name in names:
        name = name.strip()
        if not name or name == 'docker-desktop':
            continue
        config = {'docker_context': 'default', 'wsl_distribution': name}
        try:
            info = json.loads(Docker(config).run('info', '--format', '{{json .}}'))
            if info.get('OSType') != 'linux' or not info.get('ID'):
                continue
            role = 'Swarm manager' if info.get('Swarm', {}).get('ControlAvailable') else 'not a Swarm manager'
            # Bounded inventory: discovery must not hang on an unresponsive engine.
            listing = subprocess.run(Docker(config).command(['stack', 'ls', '--format', '{{.Name}} ({{.Services}} services)']),
                                     capture_output=True, text=True, timeout=10)
            stacks = ', '.join(listing.stdout.splitlines()) if listing.returncode == 0 else ''
            targets.append((config, f'WSL: {name} - {role}' + (f' - {stacks}' if stacks else '')))
        except (OSError, ValueError, DeploymentError, subprocess.TimeoutExpired):
            continue
    return targets


def select_target():
    from scripts.deployment.docker_operations import DeploymentError
    targets = discover_wsl()
    try:
        result = subprocess.run(['docker', 'context', 'ls', '--format', '{{json .}}'],
                                capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                item = json.loads(line)
                targets.append(({'docker_context': item['Name']},
                                f'Context: {item["Name"]} - {item.get("DockerEndpoint", "")}'))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    if not targets:
        raise DeploymentError('No Docker targets found. Start Docker or the WSL distribution and retry.')
    print('Docker engines and contexts:', flush=True)
    for number, (_, description) in enumerate(targets, 1):
        print(f'  {number}. {description}', flush=True)
    while True:
        try:
            choice = ConsoleUI().text('Select Docker engine: ').strip()
        except EOFError:
            raise DeploymentError('No Docker target selected. Run deploy.py engine interactively.') from None
        if choice.isdecimal() and 1 <= int(choice) <= len(targets):
            return targets[int(choice) - 1][0]
        print(f'Enter a number from 1 to {len(targets)}.', flush=True)


def configure(path):
    from scripts.deployment.docker_operations import Docker, DeploymentError, read_settings, state_path, write_json
    config = read_settings(path)
    target = select_target()
    updated = dict(config)
    updated.pop('wsl_distribution', None)
    updated.pop('wsl_runtime_sid', None)
    updated.update(target)
    info = json.loads(Docker(updated).run('info', '--format', '{{json .}}'))
    if not info.get('ID') or info.get('OSType') != 'linux':
        raise DeploymentError('The selected target did not report a Linux Docker engine. Settings were not changed.')
    saved = state_path(path)
    state = json.loads(saved.read_text()) if saved.exists() else None
    if state:
        # Switching connection methods must not silently redirect existing state
        # to a different installation. Verify recorded volume identities first.
        docker = Docker(updated)
        volumes = state.get('volumes', {})
        if not volumes:
            raise DeploymentError('Cannot verify this existing installation: no saved volume identities. Settings were not changed.')
        for name, created in volumes.items():
            existing = docker.inspect('volume', name)
            if not existing or existing.get('CreatedAt') != created:
                raise DeploymentError(f'The selected engine does not contain the saved volume {name}. Settings were not changed.')
    document = json.loads(path.read_text())
    document.pop('wsl_distribution', None)
    document.pop('wsl_runtime_sid', None)
    document.update(target)
    if state:
        state['installation'] = {key: updated[key] for key in ('stack', 'docker_context', 'wsl_distribution') if key in updated}
        write_json(saved, state)
    write_json(path, document)
    print(f'Docker target saved: {label(updated)}\nDeployment settings: {path}', flush=True)
    return updated
