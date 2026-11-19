import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time
from uuid import UUID, uuid4

from scripts.deployment import backup_package, docker_operations as ops, tde
from scripts.deployment.encryption_keys import EncryptionKeys
from scripts.deployment.export_storage import inspect
from scripts.deployment.installation_paths import installation_directory
from rokorag.native.v1.encryption_key_pb2 import DATABASE_TDE_KEYRING

ONE_TIME_JOBS = ('one-time-db-migrate', 'one-time-clickhouse-user-scripts', 'one-time-signoz-schema-migrator')
NATIVE_RESTART_GUIDANCE = (
    'Next step: Restart the Windows Native Agent service so it loads the restored configuration. '
    'Closing and reopening the Native window alone is not sufficient.'
)
SYNC_GUIDANCE = (
    'After restarting the Windows Native Agent service, run Sync to reconcile the restored database '
    'with your current source files, or wait for the next scheduled Sync if configured. '
    'Files changed since the backup may not be reflected in search results until Sync finishes.'
)


def persistent_replicas(config, replicas):
    jobs = {config['stack'] + '_' + name for name in ONE_TIME_JOBS}
    return {name: count for name, count in replicas.items() if name not in jobs}


def phase(path, record, name):
    record.update(phase=name, error='')
    ops.write_json(path, record)


def safe_error(error):
    return str(error) if isinstance(error, (ValueError, ops.DeploymentError)) else type(error).__name__


def resume_services(docker, config, replicas, path, record):
    persistent = persistent_replicas(config, replicas)
    jobs = {name: 0 for name in replicas if name not in persistent}
    scale(docker, jobs)
    postgres = config['stack'] + '_postgres'
    phase(path, record, 'database verification')
    scale(docker, {postgres: 1})
    ops.wait_services(docker, [postgres], 300)
    tde.verify_database(docker, config)
    containers = docker.run('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + postgres).split()
    if len(containers) != 1:
        raise ValueError('Expected one PostgreSQL container for recovery verification.')
    info = docker.inspect('container', containers[0])
    if not any(m.get('Name') == record['volume'] and m.get('Destination') == '/var/lib/postgresql' for m in info['Mounts']):
        raise ValueError('PostgreSQL is not using the recorded restore volume.')
    def sql(query):
        return docker.run('exec', '--user', 'postgres', containers[0], 'psql', '-XAt',
            '-U', config['settings'].get('POSTGRES_USER', 'rokorag'),
            '-d', config['settings'].get('POSTGRES_DB', 'rokorag'), '-v', 'ON_ERROR_STOP=1', '-c', query)
    if sql('SELECT NOT pg_is_in_recovery()').strip() != 't':
        raise ValueError('PostgreSQL has not completed recovery.')
    verify_reads(sql)
    phase(path, record, 'service restart')
    scale(docker, persistent)
    active = [name for name, count in persistent.items() if count]
    if active:
        ops.wait_services(docker, active, 300)


def recheck(settings, *, yes=False):
    from scripts.deployment.restore_inputs import Cancelled
    config = ops.load_configuration(settings)
    docker = ops.Docker(config)
    ops.verify_installation_engine(docker, config, settings)
    path = installation_directory(config['stack']) / 'restore.json'
    record = json.loads(path.read_text())
    stack = ops.render(config)[0]
    if (record.get('installation_id') != config['tde']['installation_id'] or
            record.get('volume') != stack['volumes']['postgres_data']['name'] or
            record.get('image') != stack['services']['postgres']['image']):
        raise ValueError('Restore record does not match this installation, volume, or PostgreSQL image.')
    volume = docker.inspect('volume', record['volume'])
    if not volume or (record.get('volume_created') and record['volume_created'] != volume['CreatedAt']):
        raise ValueError('Recorded PostgreSQL volume is missing or replaced.')
    replicas = record['replicas']
    live = service_replicas(docker, config)
    if set(replicas) != set(live) or config['stack'] + '_postgres' not in replicas:
        raise ValueError('Recorded services are missing. Recheck cannot recreate the deployment.')
    if any(type(count) is not int or count < 0 for count in replicas.values()):
        raise ValueError('Invalid saved replica counts.')
    verifier = record.get('container', '')
    import re
    if not re.fullmatch(re.escape(config['stack']) + r'_restore_verify_[a-f0-9]{32}', verifier):
        raise ValueError('Invalid recorded verifier container name.')
    info = docker.inspect('container', verifier)
    if info and (info['State']['Running'] or info['Config']['Image'] != record['image'] or not any(
            m.get('Name') == record['volume'] and m.get('Destination') == '/var/lib/postgresql' for m in info['Mounts'])):
        raise ValueError('Verifier is running or its image/volume association changed; recheck refused.')
    print('Recheck verifies the existing database and restarts previously running services. It does not replace database files.')
    if not yes and input('Type recheck ' + config['stack'] + ' to continue: ') != 'recheck ' + config['stack']:
        raise Cancelled('Recheck cancelled; no services changed.')
    try:
        phase(path, record, 'recheck preparation')
        scale(docker, dict.fromkeys(live, 0))
        wait_stopped(docker, config, record['volume'])
        if info:
            docker.run('rm', '-v', verifier)
        key = EncryptionKeys(config, record['installation_id']).resolve(DATABASE_TDE_KEYRING)
        tde.install_mount(config, settings)
        tde.publish(config, key)
        del key
        resume_services(docker, config, replicas, path, record)
        record.update(state='completed', phase='completed', error='', volume_created=volume['CreatedAt'])
        ops.write_json(path, record)
        print('Recheck succeeded. Restore recorded as completed; no database files were replaced.')
        print(NATIVE_RESTART_GUIDANCE)
        print(SYNC_GUIDANCE)
    except BaseException as error:
        record.update(state='failed', error=safe_error(error))
        ops.write_json(path, record)
        try:
            scale(docker, dict.fromkeys(live, 0))
        except Exception:
            print('Could not confirm services stopped. Inspect Docker service status.', file=sys.stderr)
        raise ValueError('Recheck failed at ' + record['phase'] + ': ' + record['error']) from None


def verify_reads(sql):
    sql('SELECT pg_tde_verify_default_key()')
    sql("DO $$ DECLARE r record; BEGIN FOR r IN SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_am a ON a.oid=c.relam WHERE a.amname='tde_heap' AND c.relkind='r' LOOP EXECUTE format('SELECT count(*) FROM %I.%I', r.nspname, r.relname); END LOOP; END $$")
    sql("DO $$ DECLARE r record; BEGIN FOR r IN SELECT n.nspname,c.relname,a.attname FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_type t ON t.oid=a.atttypid WHERE t.typname='vector' AND c.relkind='r' AND NOT a.attisdropped LOOP EXECUTE format('SELECT %I <-> %I FROM %I.%I WHERE %I IS NOT NULL LIMIT 1',r.attname,r.attname,r.nspname,r.relname,r.attname); END LOOP; END $$")


def validate_archive(path, major, budget):
    """Validate all members before Docker is allowed to extract anything."""
    with tarfile.open(path, 'r:') as archive:
        names, total = set(), 0
        for member in archive:
            name = member.name.removeprefix('./').rstrip('/')
            if name in {'', '.'} and member.isdir():
                continue
            if (not backup_package.safe_name(name) or name in names or
                    not (member.isfile() or member.isdir()) or member.mode & 0o7000):
                raise ValueError('Unsafe or duplicate database archive member.')
            names.add(name)
            total += member.size
            if total > budget:
                raise ValueError('Database exceeds the restore capacity budget.')
        required = {'PG_VERSION', 'global/pg_control', 'backup_manifest', 'pg_tde/wal_keys'}
        if not required <= names:
            raise ValueError('Incomplete physical database backup.')
        versions = [m for m in archive.getmembers() if m.name.removeprefix('./') == 'PG_VERSION']
        if versions[0].size > 16 or archive.extractfile(versions[0]).read().decode().strip() != major:
            raise ValueError('PostgreSQL major version mismatch.')


def require_offline(docker, config):
    if docker.run('service', 'ls', '-q', '--filter', 'label=com.docker.stack.namespace=' + config['stack']).strip():
        raise ValueError('Stop/remove this installation stack before recovery. No services were changed.')


def service_replicas(docker, config):
    ids = docker.run('service', 'ls', '-q', '--filter', 'label=com.docker.stack.namespace=' + config['stack']).split()
    services = json.loads(docker.run('service', 'inspect', *ids)) if ids else []
    result = {}
    for service in services:
        spec = service['Spec']
        if 'Replicated' not in spec['Mode']:
            raise ValueError('Restore requires replicated services; stop global services manually first.')
        result[spec['Name']] = spec['Mode']['Replicated']['Replicas']
    return result


def scale(docker, replicas):
    if replicas:
        docker.run('service', 'scale', '--detach', *[f'{name}={count}' for name, count in replicas.items()])


def wait_stopped(docker, config, volume):
    for _ in range(120):
        if not docker.run('ps', '-q', '--filter', 'label=com.docker.stack.namespace=' + config['stack']).strip() and not docker.run('ps', '-q', '--filter', 'volume=' + volume).strip():
            return
        time.sleep(1)
    raise ValueError('Containers are still running; database replacement was not started.')


def restore(settings, package, staging, progress=print, *, identity_file=None, yes=False):
    from shared.audit_context import AuditContext
    from scripts.deployment.host_audit import record
    from scripts.deployment.restore_inputs import backup_file

    package = backup_file(package)
    config = ops.load_configuration(settings)
    context = AuditContext('local-host', str(os.geteuid()), 'host recovery command', '', str(uuid4()), 'system')
    target = 'host-uid:' + str(os.geteuid())
    record(config, context, 'backup.restore', 'attempt', 'REQUESTED', target, required=False)
    try:
        result = _restore(settings, package, staging, progress, identity_file=identity_file, yes=yes)
    except BaseException:
        record(config, context, 'backup.restore', 'failed', 'OPERATION_DID_NOT_COMPLETE', target, required=False)
        raise
    record(config, context, 'backup.restore', 'succeeded', 'COMPLETED', target, required=False)
    return result


def _restore(settings, package, staging, progress=print, *, identity_file=None, yes=False):
    from scripts.deployment.restore_inputs import backup_file, read_identity, Cancelled
    package = backup_file(package)
    config = ops.load_configuration(settings)
    docker = ops.Docker(config)
    ops.verify_installation_engine(docker, config, settings)
    staging = Path(staging).expanduser().absolute()
    if not staging.exists():
        # Check the existing ancestor before creating anything on an unsuitable mount.
        ancestor = staging.parent
        while not ancestor.exists():
            ancestor = ancestor.parent
        inspect(ancestor)
        staging.mkdir(parents=True, mode=0o700)
    inspect(staging)
    if staging.stat().st_uid != 0 or staging.stat().st_mode & 0o077:
        raise ValueError('Restore staging must be root-owned with mode 0700.')
    state = installation_directory(config['stack']) / 'restore.json'
    if state.exists() and json.loads(state.read_text()).get('state') != 'completed':
        raise ValueError('A restore record already exists. Inspect it before starting another recovery.')
    budget = (shutil.disk_usage(staging).free - 10 * 1024**3) // 3
    if budget <= 0:
        raise ValueError('Insufficient staging space above the 10 GiB reserve.')
    from scripts.deployment.restore_inputs import verified_input
    from scripts.deployment.export_storage import paths
    with verified_input(package, identity_file, staging, budget, paths(config)['export_path'],
                        interactive=sys.stdin.isatty(), progress=progress) as (package, files, manifest):
        metadata = manifest['metadata']
        from scripts.deployment import tde_recovery
        included = tde_recovery.validate_manifest(manifest)
        if not included:
            progress('Legacy backup: the original TDE keyring must remain available through Native.', flush=True)
        original = str(UUID(metadata['installation_id']))
        if original != config.get('tde', {}).get('installation_id'):
            raise ValueError('Use the original installation settings and Native pairing for this backup.')
        stack = ops.render(config)[0]
        image = stack['services']['postgres']['image']
        if metadata.get('image') != image:
            raise ValueError('Restore requires the same PostgreSQL image as the backup. Use its original release.')
        pgdata = stack['services']['postgres']['environment']['PGDATA']
        if not pgdata.startswith('/var/lib/postgresql/') or '..' in pgdata.split('/'):
            raise ValueError('Unsupported PostgreSQL data path.')
        major = str(metadata['postgres_version']).split('.')[0]
        archive = files / 'database.tar'
        validate_archive(archive, major, budget)
        docker_root = docker.run('info', '--format', '{{.DockerRootDir}}').strip()
        if shutil.disk_usage(docker_root).free < archive.stat().st_size + 10 * 1024**3:
            raise ValueError('Insufficient Docker storage above the 10 GiB reserve.')
        progress('Retrieving the original TDE key from Native…', flush=True)
        key = EncryptionKeys(config, original).resolve(DATABASE_TDE_KEYRING)
        if included:
            import hashlib
            import hmac
            if not hmac.compare_digest(hashlib.sha256(key).hexdigest(), metadata['tde_recovery']['sha256']):
                raise ValueError('Native TDE key differs from this backup; database replacement refused.')
        tde.install_mount(config, settings)
        tde.publish(config, key)
        del key
        volume = stack['volumes']['postgres_data']['name']
        existing = docker.inspect('volume', volume)
        if not existing:
            raise ValueError('The existing PostgreSQL volume was not found.')
        relative = pgdata.removeprefix('/var/lib/postgresql/')
        if relative != major + '/docker':
            raise ValueError('Unsupported database layout; no data was changed.')
        replicas = service_replicas(docker, config)
        phrase = 'restore ' + config['stack']
        progress(f'WARNING: this permanently replaces the database in {volume} with {package}.', flush=True)
        if not yes and input(f'Type {phrase} to overwrite the existing database: ') != phrase:
            raise Cancelled('Restore cancelled; existing database unchanged.')
        container = config['stack'] + '_restore_verify_' + uuid4().hex
        record = dict(state='restoring', phase='stopping services', error='', volume=volume, image=image, installation_id=original,
                      package_sha256=backup_package.checksum(package), container=container, replicas=replicas)
        ops.write_json(state, record)
        try:
            progress('Stopping application services and PostgreSQL…', flush=True)
            scale(docker, dict.fromkeys(replicas, 0))
            wait_stopped(docker, config, volume)
            if docker.inspect('volume', volume)['CreatedAt'] != existing['CreatedAt']:
                raise ValueError('PostgreSQL volume changed; replacement refused.')
            phase(state, record, 'database replacement')
            docker.run('run', '--rm', '--network', 'none', '--user', '0', '--entrypoint', '/bin/bash',
                       '--mount', f'type=volume,source={volume},target=/var/lib/postgresql', image, '-ec',
                       'test "$(readlink -m -- "$1")" = "$1"; '
                       'test ! -L "$1"; mkdir -p "$1"; '
                       'find "$1" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +; '
                       'chown 26:26 "$1"; chmod 700 "$1"', 'restore', pgdata)
            docker.run('create', '--name', container, '--network', 'none', '--user', '26:26',
                '--mount', f'type=volume,source={volume},target=/var/lib/postgresql',
                '--mount', f'type=bind,source={tde.directory(config)},target={tde.KEY_DIRECTORY},readonly',
                '--tmpfs', '/tmp:mode=1777', '--entrypoint', '/usr/pgsql-' + major + '/bin/postgres', image,
                '-D', pgdata, '-c', 'shared_preload_libraries=pg_tde', '-c', 'listen_addresses=',
                '-c', 'unix_socket_directories=/tmp', '-c', 'archive_mode=off', '-c', 'restore_command=')
            progress('Restoring the existing database in ' + volume + '…', flush=True)
            with archive.open('rb') as stream:
                copied = subprocess.run(docker.command(['cp', '-', container + ':' + pgdata]),
                                        stdin=stream, capture_output=True)
            if copied.returncode:
                raise ValueError('Database extraction failed; restore volume retained.')
            docker.run('start', container)
            phase(state, record, 'database verification')
            progress('Checking database recovery and encrypted table access…', flush=True)
            user = config['settings'].get('POSTGRES_USER', 'rokorag')
            database = config['settings'].get('POSTGRES_DB', 'rokorag')
            def sql(query):
                return docker.run('exec', container, 'psql', '-h', '/tmp', '-XAt', '-U', user,
                                  '-d', database, '-v', 'ON_ERROR_STOP=1', '-c', query)
            for _ in range(120):
                try:
                    if sql('SELECT NOT pg_is_in_recovery()').strip() == 't':
                        break
                except ops.DeploymentError:
                    pass
                time.sleep(1)
            else:
                raise ValueError('Restored database did not become ready; isolated container retained for diagnosis.')
            verify_reads(sql)
            docker.run('stop', '--time', '60', container)
            docker.run('rm', '-v', container)
            progress('Database recovery verified. Restarting application services…', flush=True)
            resume_services(docker, config, replicas, state, record)
            record.update(state='completed', phase='completed', error='', volume_created=docker.inspect('volume', volume)['CreatedAt'])
            ops.write_json(state, record)
            progress('Database restore completed in the existing volume. Previously running services restarted.', flush=True)
            progress(NATIVE_RESTART_GUIDANCE, flush=True)
            progress(SYNC_GUIDANCE, flush=True)
        except BaseException as error:
            record['state'] = 'failed'
            record['error'] = safe_error(error)
            ops.write_json(state, record)
            try:
                scale(docker, dict.fromkeys(replicas, 0))
                docker.run('stop', '--time', '60', container, check=False)
            except Exception:
                print('Could not confirm all services stopped. Inspect service status before proceeding.', file=sys.stderr)
            detail = str(error) if isinstance(error, (ValueError, ops.DeploymentError)) else type(error).__name__
            raise ValueError('Restore failed after confirmation; the database may have been replaced. '
                             f'No automatic rollback was performed. Review {state}. ' + detail) from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument('--help', '-h', action='store_true')
    parser.add_argument('action', choices=['restore'], nargs='?')
    parser.add_argument('--config', type=Path, default=Path('/var/lib/rokorag/installations/rokorag/settings.json'))
    parser.add_argument('--package', type=Path)
    parser.add_argument('--staging', type=Path)
    parser.add_argument('--identity-file', type=Path)
    parser.add_argument('--yes', action='store_true')
    parser.add_argument('--recheck', action='store_true')
    args = parser.parse_args(argv)
    if args.help:
        print(Path(__file__).with_name('restore-help.txt').read_text())
        return 0
    if args.recheck and (args.package or args.staging or args.identity_file):
        parser.error('--recheck does not accept backup, staging, or age key arguments.')
    if not sys.stdin.isatty() and not (args.yes and (args.recheck or (args.package and args.staging and args.identity_file))):
        parser.error('Without a terminal, supply --package, --staging, --identity-file and --yes. Use --help for examples.')
    if os.name != 'posix' or os.geteuid() != 0:
        parser.error('Run recovery as root on the Linux Docker host.')
    os.umask(0o077)
    from shared.native_enrollment import installation_lock
    from scripts.deployment.restore_inputs import choose_backup, prompt, Cancelled
    from scripts.deployment.export_storage import paths
    try:
        config = ops.load_configuration(args.config)
        if not args.recheck:
            print('Restore replaces the existing database and temporarily stops application services.')
        with installation_lock(installation_directory(config['stack']) / 'identity'):
            if args.recheck:
                recheck(args.config, yes=args.yes)
                return 0
            state = installation_directory(config['stack']) / 'restore.json'
            if state.exists() and json.loads(state.read_text()).get('state') != 'completed':
                raise ValueError(f'An unresolved restore record exists: {state}. Review it before retrying; it has not been cleared.')
            if not args.package:
                args.package = choose_backup(paths(config)['export_path'])
            from scripts.deployment.restore_inputs import backup_path
            args.package = backup_path(args.package, interactive=sys.stdin.isatty())
            if not args.staging:
                default = '/var/lib/rokorag-restore/' + config['stack']
                args.staging = Path(prompt(f'Private restore workspace [{default}] (q to cancel): ') or default)
            restore(args.config, args.package, args.staging, identity_file=args.identity_file, yes=args.yes)
        print('Check Console login, restored documents, and a retrieval query.')
        return 0
    except Cancelled as error:
        print(str(error))
        return 1
    except (KeyboardInterrupt, EOFError):
        print('\nRestore cancelled before database replacement.', file=sys.stderr)
        return 130
    except (ValueError, OSError, ops.DeploymentError) as error:
        print('Restore could not complete: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
