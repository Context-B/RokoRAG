"""Bridge the Windows SDK executor to the shared RokoRAG deployment rules.

The C# entry point calls main with a profile, release and isolated state root.
Planning reads only files. Image source actions save per-release registry
selections. Enrollment contacts Native and persists credentials.
Preparation writes scoped mounts for the executor. Secrets never enter the plan.
"""
from urllib.parse import urlsplit, urlunsplit
import argparse
import json
import base64
import ipaddress
import secrets
import socket
import sys
from pathlib import Path

from scripts.deployment import docker_operations as ops
from scripts.deployment import release_artifacts
from scripts.deployment.installation_paths import installation_base
from shared.ingress import validate, settings_for
from shared.native_enrollment import ensure_controller, atomic_write
from scripts.deployment.native_compatibility import check_remote
from scripts.deployment.swarm_credentials import generated_secret
from scripts.deployment import windows_ingress


def normalize_profile(config, path):
    """Normalize a validated Windows profile for the existing service resolver."""
    config = dict(config)
    if config.get('version') != 2 or config.get('runtime') != 'wsl-containers':
        raise ValueError('Expected a version 2 WSL Containers profile.')
    # The common renderer checks the version of its original settings contract.
    config.update(version=1, images={}, secrets={}, _backup_staging_ready=False)
    config['ingress'] = validate(config['ingress'])
    config['settings'] = settings_for(config)
    # Windows profiles predating audio support also start with transcription switched off.
    config['settings']['DOCLING_AUDIO_DEFAULT'] = 'false'
    config['settings']['STACK_NAME'] = config['stack']
    ops.validate_profile_settings(config, path)
    return config


def load_profile(path):
    """Read a saved Windows profile and return settings for the shared resolver."""
    return normalize_profile(json.loads(path.read_text(encoding='utf-8-sig')), path)


def gateway_endpoint(endpoint, local_addresses):
    """Use WSL's host loopback alias when the saved endpoint identifies this Windows host."""
    parsed = urlsplit(endpoint)
    local = {ipaddress.ip_address(value.split('%')[0]) for value in local_addresses}
    try:
        addresses = {ipaddress.ip_address(parsed.hostname.split('%')[0])}
    except ValueError:
        if parsed.hostname == 'localhost':
            addresses = {ipaddress.ip_address('127.0.0.1')}
        else:
            try:
                addresses = {ipaddress.ip_address(result[4][0].split('%')[0])
                             for result in socket.getaddrinfo(parsed.hostname, None)}
            except socket.gaierror:
                return endpoint
    if addresses and all(address.is_loopback or address in local for address in addresses):
        return urlunsplit(parsed._replace(netloc=f'host.wslc.internal:{parsed.port or 443}'))
    return endpoint


def resolve(config, release, state, *, paired=False, local_addresses=()):
    """Return rendered stack and config bytes, selecting matching release recipes."""
    if paired:
        identity = json.loads((state / 'identity/identity.json').read_text())
        # Windows uses the enrollment endpoint directly. Containers reach that same
        # listener through the SDK host-loopback alias while retaining the pinned TLS name.
        identity['endpoint'] = gateway_endpoint(identity['endpoint'], local_addresses)
        config['native_pairing'] = dict(protocol_version=3, identity=identity,
                                        credential={'key': 'native_key', 'certificate': 'native_certificate'})
    stack, _, assets = ops.render(config, defer_native_credentials=not paired, release_root=release)
    # Setup can package the same image under different installer versions.
    # Show the version operators see in Windows Setup for this deployment.
    if release and (metadata := release.parent / 'installer-manifest.json').is_file():
        version = json.loads(metadata.read_text(encoding='utf-8-sig'))['InstallerVersion']
        console = stack['services']['console']
        console['environment']['ROKORAG_RELEASE_VERSION'] = version
        help_dir = release.parent / 'help'
        if (help_dir / 'index.html').is_file():
            console['volumes'].append(dict(type='bind', source=str(help_dir.resolve()),
                                           target='/app/console/static/wslc-help', read_only=True))
            console['environment']['ROKORAG_WSLC_HELP'] = '1'
    wsl = config.get('wsl_containers', {})
    budget = wsl.get('postgres_memory_mib')
    # Direct planning can read a saved profile before Setup has written its migration.
    if 'postgres_memory_gib' in wsl:
        if budget is not None:
            raise ValueError('Conflicting PostgreSQL memory budgets in deployment profile.')
        budget = wsl['postgres_memory_gib'] * 1024
    if budget is not None:
        # Startup reads this same MiB value to size PostgreSQL inside its container limit.
        postgres = stack['services']['postgres']
        postgres.setdefault('deploy', {}).setdefault('resources', {}).setdefault('limits', {})['memory'] = f'{budget}m'
        postgres['environment']['ROKORAG_POSTGRES_MEMORY_MIB'] = str(budget)
        # Parallel index workers share maintenance_work_mem and need space for their control data.
        postgres['shm_size'] = f'{min(budget // 16, 8192) + 64}m'
    if config['observability']:
        from scripts.deployment.windows_monitoring import configure_monitoring
        configure_monitoring(stack, assets, release, config['stack'])
    for service in ('console', 'rokorag'):
        stack['services'][service]['environment']['ROKORAG_WINDOWS_EXPORTS'] = '1'
    stack['volumes']['backup_staging'] = {'name': config['stack'] + '-backup-staging'}
    stack['volumes']['backup_jobs'] = {'name': config['stack'] + '-backup-jobs'}
    stack['services']['console']['volumes'].append(dict(type='volume', source='backup_jobs',
                                                        target='/var/lib/rokorag/backup-jobs'))
    stack['services']['postgres']['volumes'].append(dict(type='volume', source='backup_staging',
                                                         target='/run/rokorag-backup-export'))
    return stack, assets


def enroll(config, release, state, request=None):
    """Enroll or renew using the terminal or a pairing code delivered through stdin."""
    def installer_code(_message):
        """Fail without prompting when the wizard did not authorize a new pairing."""
        code = request.pop('pairing_code', None)
        if not isinstance(code, str) or not code.startswith('rokorag-pair:v3:'):
            raise ValueError('A Native pairing is required. Return to Windows Setup to retry.')
        return code

    options = {} if request is None else {'prompt': installer_code, 'refresh_authorization': bool(request.get('pairing_code'))}
    ensure_controller(state / 'identity', compatibility=lambda identity: check_remote(release, identity), **options)


def materialize(config, state, stack, assets):
    """Publish config bytes and authorized per-service mounts in the private state root."""
    for key, content in assets.items():
        path = state / 'configs' / key
        if not path.exists():
            atomic_write(path, content)
    files = {}
    for key in stack['secrets']:
        if key in ('native_application_certificate', 'native_application_key'):
            # Renewal atomically replaces the file. Include its digest in the
            # gateway spec so replacement attaches the new inode at the same path.
            path = state / 'identity' / ('client.pem' if key.endswith('certificate') else 'key.pem')
            stack['services']['native-gateway']['deploy']['labels'][key] = ops.digest(path.read_bytes())
            files[key] = str(path)
            continue
        if key not in ops.SECRET_KEYS:
            raise ValueError(f'Unmapped secret: {key}')
        path = state / 'secrets' / key
        if not path.exists():
            new_monitoring_key = (key in {'SIGNOZ_TOKENIZER_JWT_SECRET', 'SIGNOZ_USER_ROOT_PASSWORD'}
                                  and not (state / 'secrets/monitoring-initialized').exists())
            if (state / 'runtime.json').exists() and not new_monitoring_key:
                raise ValueError(f'Saved deployment secret is missing: {key}')
            atomic_write(path, generated_secret(key))
        files[key] = str(path)
    if config['observability']:
        atomic_write(state / 'secrets/monitoring-initialized', '1')
    for service in stack['services'].values():
        mounts = service.setdefault('volumes', [])
        for item in service.pop('configs', []):
            mounts.append(dict(type='bind', source=str(state / 'configs' / item['source']),
                               target=item['target'], read_only=True))
        for item in service.pop('secrets', []):
            mounts.append(dict(type='bind', source=files[item['source']],
                               target='/run/secrets/' + item['target'], read_only=True))
    return stack


def database_key(config, state):
    """Resolve the Native TDE key or store a new Percona key for a verified empty volume.

    The executor supplies its installation UUID and optional candidate on stdin.
    The base64 result goes only to the executor's redirected pipe.
    """
    from scripts.deployment.encryption_keys import EncryptionKeys
    from rokorag.native.v1.encryption_key_pb2 import DATABASE_TDE_KEYRING
    config['native_pairing'] = {'identity': json.loads((state / 'identity/identity.json').read_text())}
    request = json.load(sys.stdin)
    keys = EncryptionKeys(config, request['installation_id'])
    if not keys.status(DATABASE_TDE_KEYRING):
        if not request.get('candidate'):
            print('missing')
            return
        candidate = base64.b64decode(request['candidate'], validate=True)
        keys.store_once(DATABASE_TDE_KEYRING, candidate)
        if keys.resolve(DATABASE_TDE_KEYRING) != candidate:
            raise ValueError('Native TDE key read-back failed.')
    print(base64.b64encode(keys.resolve(DATABASE_TDE_KEYRING)).decode())


def main():
    """Read command-line paths and send a non-secret resolved stack to stdout."""
    if sys.argv[1:2] == ['validate-certificate'] and len(sys.argv) == 2:
        request = json.load(sys.stdin)
        print(json.dumps(windows_ingress.import_revision(request['hostname'], request)))
        return
    if sys.argv[1:2] == ['normalize'] and len(sys.argv) == 3:
        from shared.public_urls import persistent_configuration
        profile = persistent_configuration(json.load(sys.stdin))
        normalize_profile(profile, Path(sys.argv[2]))
        print(json.dumps(profile))
        return
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['plan', 'capture-image-sources', 'refresh-image-sources',
                                          'enroll', 'prepare', 'key', 'generator', 'administrator',
                                          'verify-gateway', 'images', 'verify-restored-database', 'restore-credentials', 'backup-worker', 'reconcile-claude-signin', 'certificate',
                                          'import-certificate', 'generate-certificate'])
    for arg in ('profile', 'release', 'base'):
        parser.add_argument(arg, type=Path)
    parser.add_argument('--local-address', action='append', default=[])
    parser.add_argument('--installer-input', action='store_true')
    args = parser.parse_args()
    config = load_profile(args.profile)
    state = args.base / config['stack']
    with installation_base(args.base):
        if args.action == 'refresh-image-sources':
            from scripts.deployment.image_sources import refresh_attempt
            refresh_attempt(args.release, state, json.load(sys.stdin))
            return
        if args.action == 'capture-image-sources':
            from scripts.deployment.image_sources import receipt
            receipt(args.release, state, capture=True)
            return
        if args.action == 'verify-restored-database':
            import subprocess
            from scripts.deployment.backup_package import verify_reads

            def sql(query):
                """Read encrypted tables in the owned candidate through its local PostgreSQL socket."""
                command = ['wslc', '--session', config['stack'], 'exec', '-u', 'postgres', config['stack'] + '-postgres',
                           'psql', '-XAt', '-v', 'ON_ERROR_STOP=1', '-U', config['settings'].get('POSTGRES_USER', 'rokorag'),
                           '-d', config['settings'].get('POSTGRES_DB', 'rokorag'), '-c', query]
                if subprocess.run(command, capture_output=True).returncode:
                    raise ValueError('The restored database failed its encrypted data and vector read checks.')
            verify_reads(sql)
            return
        if args.action == 'restore-credentials':
            material = json.load(sys.stdin)
            required = {name for name in ops.SECRET_KEYS if (state / 'secrets' / name).is_file()}
            provided = material['secrets']
            if (not required <= provided.keys() <= ops.SECRET_KEYS or not material['maintenance']['active']
                    or any(not isinstance(value, str) or not value for value in provided.values())
                    or any(material[name] != config['settings'].get(key, 'rokorag')
                           for name, key in [('postgres_user', 'POSTGRES_USER'), ('postgres_db', 'POSTGRES_DB')])):
                raise ValueError('Application credentials are incompatible with this installation.')
            for name, value in material['secrets'].items():
                atomic_write(state / 'secrets' / name, value)
            atomic_write(state / 'identity-maintenance/state.json', json.dumps(material['maintenance']))
            return
        if args.action == 'backup-worker':
            from scripts.deployment.windows_exports import run_worker
            run_worker(config, state, args.release)
            return
        if args.action == 'reconcile-claude-signin':
            from scripts.deployment.windows_identity import reconcile_claude
            print(reconcile_claude(config, state))
            return
        if args.action == 'images':
            from scripts.deployment.windows_images import estimate_archive, write_archive
            archive = release_artifacts.read_manifest(args.release)['imageArchive']
            request = json.load(sys.stdin)
            if request.get('estimate'):
                print(json.dumps(estimate_archive(request['source'], request['references'],
                                                  request['installed'], request['layers'])))
                return
            write_archive(args.release / archive['path'], request['destination'], request['references'])
            return
        if args.action == 'verify-gateway':
            import subprocess
            from deployment.swarm.native_credentials import check_gateway_transport
            def probe(program):
                """Run the Console probe and preserve its status lines if verification fails."""
                result = subprocess.run(
                    ['wslc', '--session', config['stack'], 'exec', config['stack'] + '-console', 'python', '-c', program],
                    check=True, capture_output=True, text=True)
                if result.stdout.strip().splitlines()[-1:] != ['READY']:
                    print(result.stdout.strip(), file=sys.stderr)
                return result.stdout
            check_gateway_transport(probe)
            return
        if args.action == 'generator':
            from scripts.deployment.tde import GENERATE_KEYRING
            print(GENERATE_KEYRING)
            return
        if args.action == 'key':
            database_key(config, state)
            return
        if args.action == 'enroll':
            release_artifacts.verify_files(args.release)
            enroll(config, args.release, state, json.load(sys.stdin) if args.installer_input else None)
            return
        if args.action == 'certificate':
            windows_ingress.prepare(config, state, args.release)
            return
        if args.action in ('import-certificate', 'generate-certificate'):
            request = json.load(sys.stdin)
            generated = args.action == 'generate-certificate'
            ingress = validate(dict(config['ingress'], mode='generated' if generated else 'manual', revision=request['revision']))
            target = state / 'ingress/certificates' / ingress['revision']
            if generated:
                windows_ingress.generate_revision(ingress, target)
            else:
                windows_ingress.import_revision(ingress['hostname'], request, target)
            return
        if args.action == 'prepare':
            (state / 'backup-exports/control').mkdir(parents=True, exist_ok=True)
            windows_ingress.prepare(config, state, args.release)
        stack, assets = resolve(config, args.release, state, paired=args.action in ('prepare', 'administrator'),
                                local_addresses=args.local_address)
        from deployment.swarm.native_credentials import APPLICATION_CLIENTS
        for name, spec in stack['services'].items():
            memberships = set(spec['networks'])
            if ('native-access' in memberships) != (name in APPLICATION_CLIENTS or name == 'native-gateway'):
                raise ValueError(f'Unexpected Native network membership for {name}.')
            if name == 'native-gateway' and (memberships != {'native-access'} or spec.get('ports')):
                raise ValueError('Native gateway requires an isolated network and no published ports.')
            if name != 'native-gateway' and any(item['source'].startswith('native_application_')
                                                for item in spec.get('secrets', [])):
                raise ValueError(f'Unexpected Native credential mount for {name}.')
        routes = windows_ingress.configure(config, stack)
        if args.action == 'administrator':
            from scripts.deployment.windows_identity import initialize
            initialize(config, state, materialize(config, state, stack, assets),
                       json.load(sys.stdin) if args.installer_input else None)
            return
        if args.action == 'prepare':
            proof = state / 'ingress/control/bootstrap'
            if not proof.exists():
                atomic_write(proof, secrets.token_hex(32))
            routes['http']['middlewares']['https-management']['headers']['customRequestHeaders'][
                'X-RokoRAG-HTTPS-Bootstrap'] = proof.read_text()
            import yaml
            atomic_write(state / 'ingress/dynamic/routes.yml', yaml.safe_dump(routes))
            materialize(config, state, stack, assets)
        print(json.dumps(stack))


if __name__ == '__main__':
    main()
