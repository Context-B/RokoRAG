import argparse
import getpass
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import time
from uuid import UUID, uuid4

from scripts.deployment import backup_package, docker_operations as ops, tde
from scripts.deployment.encryption_keys import EncryptionKeys
from scripts.deployment.export_storage import inspect
from scripts.deployment.installation_paths import installation_directory
from rokorag.native.v1.encryption_key_pb2 import DATABASE_TDE_KEYRING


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


def restore(settings, package, staging, progress=print):
    config = ops.load_configuration(settings)
    docker = ops.Docker(config)
    ops.verify_installation_engine(docker, config, settings)
    inspect(staging)
    if staging.stat().st_uid != 0 or staging.stat().st_mode & 0o077:
        raise ValueError('Restore staging must be root-owned with mode 0700.')
    state = installation_directory(config['stack']) / 'restore.json'
    if state.exists() and json.loads(state.read_text()).get('state') != 'completed':
        raise ValueError('A restore record already exists. Inspect it before starting another recovery.')
    budget = (shutil.disk_usage(staging).free - 10 * 1024**3) // 3
    if budget <= 0:
        raise ValueError('Insufficient staging space above the 10 GiB reserve.')
    identity = getpass.getpass('Backup age private key (hidden): ').strip()
    progress('Decrypting and checking the backup package…', flush=True)
    with backup_package.verified(package, identity, directory=staging, max_bytes=budget) as (files, manifest):
        metadata = manifest['metadata']
        if metadata.get('backup_type') != 'full' or set(manifest['files']) != {'database.tar'}:
            raise ValueError('Expected a full database export.')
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
        tde.install_mount(config, settings)
        tde.publish(config, key)
        del key, identity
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
        if input(f'Type {phrase} to overwrite the existing database: ') != phrase:
            raise ValueError('Restore cancelled; existing database unchanged.')
        container = config['stack'] + '_restore_verify_' + uuid4().hex
        record = dict(state='restoring', volume=volume, image=image, installation_id=original,
                      package_sha256=backup_package.checksum(package), container=container, replicas=replicas)
        ops.write_json(state, record)
        try:
            progress('Stopping application services and PostgreSQL…', flush=True)
            scale(docker, dict.fromkeys(replicas, 0))
            wait_stopped(docker, config, volume)
            if docker.inspect('volume', volume)['CreatedAt'] != existing['CreatedAt']:
                raise ValueError('PostgreSQL volume changed; replacement refused.')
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
            sql('SELECT pg_tde_verify_default_key()')
            sql("DO $$ DECLARE r record; BEGIN FOR r IN SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_am a ON a.oid=c.relam WHERE a.amname='tde_heap' AND c.relkind='r' LOOP EXECUTE format('SELECT count(*) FROM %I.%I', r.nspname, r.relname); END LOOP; END $$")
            sql("DO $$ DECLARE r record; BEGIN FOR r IN SELECT n.nspname,c.relname,a.attname FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_type t ON t.oid=a.atttypid WHERE t.typname='vector' AND c.relkind='r' AND NOT a.attisdropped LOOP EXECUTE format('SELECT %I <-> %I FROM %I.%I WHERE %I IS NOT NULL LIMIT 1',r.attname,r.attname,r.nspname,r.relname,r.attname); END LOOP; END $$")
            docker.run('stop', '--time', '60', container)
            docker.run('rm', '-v', container)
            progress('Database recovery verified. Restarting application services…', flush=True)
            postgres = config['stack'] + '_postgres'
            if replicas.get(postgres, 0):
                scale(docker, {postgres: replicas[postgres]})
                ops.wait_services(docker, [postgres], 300)
                tde.verify_database(docker, config)
            scale(docker, replicas)
            active = [name for name, count in replicas.items() if count]
            if active:
                ops.wait_services(docker, active, 300)
            record.update(state='completed', volume_created=docker.inspect('volume', volume)['CreatedAt'])
            ops.write_json(state, record)
            progress('Database restore completed in the existing volume. Previously running services restarted.', flush=True)
        except Exception:
            scale(docker, dict.fromkeys(replicas, 0))
            docker.run('stop', '--time', '60', container, check=False)
            record['state'] = 'failed'
            ops.write_json(state, record)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['restore'])
    parser.add_argument('--config', type=Path, default=Path('/var/lib/rokorag/installations/rokorag/settings.json'))
    parser.add_argument('--package', type=Path)
    parser.add_argument('--staging', type=Path)
    args = parser.parse_args()
    if os.name != 'posix' or os.geteuid() != 0:
        parser.error('Run recovery as root on the Linux Docker host.')
    os.umask(0o077)
    from shared.native_enrollment import installation_lock
    config = ops.load_configuration(args.config)
    with installation_lock(installation_directory(config['stack']) / 'identity'):
        if args.action == 'restore':
            if not args.package or not args.staging:
                parser.error('Restore requires --package and an existing private --staging directory.')
            restore(args.config, args.package, args.staging)


if __name__ == '__main__':
    main()
