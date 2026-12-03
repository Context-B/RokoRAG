"""Native-backed TDE provisioning and volatile host key delivery."""
import argparse
import json
import os
from pathlib import Path
from scripts.deployment.installation_paths import service_code_root
import subprocess
import sys
import tempfile
from uuid import UUID, uuid4

from scripts.deployment.encryption_keys import EncryptionKeys, EncryptionKeyError
from rokorag.native.v1.encryption_key_pb2 import DATABASE_TDE_KEYRING

PG_UID = 26  # postgres in the pinned Percona image; checked by image acceptance.
KEY_DIRECTORY = '/run/rokorag-keys'


def directory(config):
    from scripts.deployment.installation_paths import installation_directory
    installation_directory(config['stack'])  # Validate the installation name.
    return Path('/run/rokorag') / config['stack'] / 'tde'


def verify_mount(path):
    result = subprocess.run(['findmnt', '--json', '--mountpoint', str(path),
                             '--output', 'FSTYPE,OPTIONS'], capture_output=True, text=True)
    if result.returncode:
        raise ValueError('TDE key storage is not mounted; key material was not written.')
    mounts = json.loads(result.stdout).get('filesystems', [])
    if len(mounts) != 1 or mounts[0]['fstype'] != 'tmpfs' or 'noswap' not in mounts[0]['options'].split(','):
        raise ValueError('TDE requires a dedicated tmpfs,noswap mount; key material was not written.')


def publish(config, key):
    path = directory(config)
    verify_mount(path)
    if not 1 <= len(key) <= 2560:
        raise ValueError('Invalid TDE keyring size.')
    existing = path / 'tde.keyring'
    if existing.exists():
        if existing.read_bytes() != key:
            raise EncryptionKeyError('Runtime key differs from Native; stop for administrator recovery.', 'association conflict', 'publish')
        return
    temporary = path / ('.tde-keyring-' + uuid4().hex)
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(key)
            stream.flush()
            os.fchown(stream.fileno(), PG_UID, PG_UID)
        os.replace(temporary, path / 'tde.keyring')
    finally:
        temporary.unlink(missing_ok=True)


GENERATE_KEYRING = '''set -euo pipefail
initdb --encoding=UTF8 -D /work/data >/work/init.log
pg_ctl -D /work/data -l /work/server.log -o "-c shared_preload_libraries=pg_tde -c listen_addresses='' -c unix_socket_directories=/work" -w start >/dev/null
psql -X -v ON_ERROR_STOP=1 -h /work -d postgres >/work/setup.log <<'SQL'
CREATE EXTENSION pg_tde;
SELECT pg_tde_add_global_key_provider_file('generator', '/work/tde.keyring');
SELECT pg_tde_create_key_using_global_key_provider('rokorag-v1', 'generator');
SQL
pg_ctl -D /work/data -m immediate -w stop >/dev/null
'''


def generate(docker, image, path):
    # Docker's --tmpfs parser does not support noswap. Bind a temporary directory
    # on the verified host mount instead. Percona owns the binary keyring format.
    verify_mount(path)
    with tempfile.TemporaryDirectory(prefix='provision-', dir=path) as temporary:
        os.chown(temporary, PG_UID, PG_UID)
        docker.run('run', '--rm', '--network', 'none', '--read-only', '--user', str(PG_UID),
            '--mount', f'type=bind,source={temporary},target=/work',
            '--entrypoint', '/bin/bash', image, '-ec', GENERATE_KEYRING, show_stderr=True)
        key = (Path(temporary) / 'tde.keyring').read_bytes()
    if not 1 <= len(key) <= 2560:
        raise ValueError('Percona generated an unsupported TDE keyring size.')
    return key


def volume_has_data(docker, image, volume):
    # /data conflicts with the image's /data/db volume. Disable copy-up even
    # for read-only mounts so this inspection cannot populate an empty volume.
    return bool(docker.run('run', '--rm', '--network', 'none', '--read-only', '--entrypoint', '/bin/ls',
        '--mount', f'type=volume,source={volume},target=/rokorag-data-check,readonly,volume-nocopy',
        image, '-A', '/rokorag-data-check', show_stderr=True).strip())


def provision(docker, config, stack, save):
    if not config.get('native_agent'):
        raise ValueError('TDE provisioning requires Native pairing.')
    state = config.setdefault('tde', {})
    if not state.get('installation_id'):
        volume = stack['volumes']['postgres_data']['name']
        if state or (docker.inspect('volume', volume) is not None and volume_has_data(
                docker, stack['services']['postgres']['image'], volume)):
            raise EncryptionKeyError('The installation UUID is unavailable for existing database state. Restore the original deployment state; no replacement was generated.',
                                     'association unknown', 'identify installation')
        state['installation_id'] = str(uuid4())
        save()
    keys = EncryptionKeys(config, state['installation_id'])
    status = keys.describe(DATABASE_TDE_KEYRING)
    if status.available:
        key = keys.resolve(DATABASE_TDE_KEYRING)
    else:
        volume = stack['volumes']['postgres_data']['name']
        nonempty = docker.inspect('volume', volume) is not None and volume_has_data(
            docker, stack['services']['postgres']['image'], volume)
        if state.get('key_stored') or state.get('creation_attempted') or nonempty:
            raise EncryptionKeyError('TDE key is missing for an existing installation. Recover it; no replacement was generated.',
                                     'key not found', 'Status')
        key = generate(docker, stack['services']['postgres']['image'], directory(config))
        state['creation_attempted'] = True
        state['phase'] = 'storing key'
        save()
        keys.store_once(DATABASE_TDE_KEYRING, key)
        retrieved = keys.resolve(DATABASE_TDE_KEYRING)
        if retrieved != key:
            raise EncryptionKeyError('Native key read-back did not match; initialization stopped.', 'association conflict', 'Resolve')
        key = retrieved
    state['key_stored'] = True
    state['phase'] = 'key retrieved'
    save()
    publish(config, key)


def classify_volume(docker, stack):
    volume = stack['volumes']['postgres_data']['name']
    image = stack['services']['postgres']['image']
    if docker.inspect('volume', volume) is None or not volume_has_data(docker, image, volume):
        return 'empty'
    pgdata = stack['services']['postgres']['environment']['PGDATA']
    relative = pgdata.removeprefix('/var/lib/postgresql/')
    if relative == pgdata or '..' in relative.split('/'):
        return 'unknown'
    result = docker.run('run', '--rm', '--network', 'none', '--read-only',
        '--mount', f'type=volume,source={volume},target=/probe,readonly,volume-nocopy',
        '--entrypoint', '/bin/sh', image, '-c',
        'if test -s "$1/PG_VERSION" && test -s "$1/global/pg_control"; then echo cluster; else echo partial; fi',
        'probe', '/probe/' + relative)
    return 'recognizable PostgreSQL cluster' if result.strip() == 'cluster' else 'incomplete initialization'


def prepare(workflow):
    config = workflow.choices.config
    operation = 'mount runtime key storage'
    try:
        install_mount(config, workflow.request.config)
        operation = 'provision key'
        provision(workflow.docker, config, workflow.stack,
                  lambda: workflow.ops.save_state(workflow.saved, config))
        operation = 'install key loader'
        install_loader(config, workflow.request.config)
    except (EncryptionKeyError, ValueError, OSError, subprocess.CalledProcessError) as error:
        state = config.get('tde', {})
        category = getattr(error, 'category', 'runtime key storage failure')
        operation = getattr(error, 'operation', operation)
        raise ValueError(f"TDE {operation} failed: {category}. Installation UUID={state.get('installation_id', 'unknown')}; "
                         "purpose=DATABASE_TDE_KEYRING. Data and keys are preserved. "
                         "Restore Native access and rerun setup, or use the explicit installation reset.") from error


def units(config, settings):
    from scripts.deployment.ingress_service import unit_text
    path = directory(config)
    mount_name = subprocess.run(['systemd-escape', '--path', '--suffix=mount', str(path)],
                                capture_output=True, text=True, check=True).stdout.strip()
    mount = f'''[Unit]
Description=RokoRAG volatile TDE key storage
Before=docker.service
[Mount]
What=tmpfs
Where={path}
Type=tmpfs
Options=noswap,size=128m,mode=0700,uid={PG_UID},gid={PG_UID},nodev,nosuid,noexec
[Install]
RequiredBy=docker.service
'''
    loader = unit_text(str(Path(sys.executable).absolute()), str(service_code_root()),
                       str(Path(settings).resolve())).replace('HTTPS certificate management', 'TDE key retrieval')
    loader = loader.replace('After=docker.service network-online.target\nRequires=docker.service',
        f'After=network-online.target {mount_name}\nWants=network-online.target\nRequires={mount_name}\nStartLimitIntervalSec=0')
    loader = loader.replace('Type=simple', 'Type=oneshot\nRemainAfterExit=yes')
    loader = loader.replace('UMask=0077', 'UMask=0077\nLimitCORE=0\nMemorySwapMax=0')
    loader = loader.replace('deployment.ingress_service', 'deployment.tde')
    return mount_name, mount, 'rokorag-tde-' + config['stack'] + '.service', loader


def install_mount(config, settings):
    from scripts.deployment.ingress_service import install_unit
    mount_name, mount, _, _ = units(config, settings)
    # Do not restart an active mount: containers may still hold the old mount.
    target = Path('/etc/systemd/system') / mount_name
    if target.exists() and target.read_text() != mount:
        raise ValueError('TDE mount configuration changed; stop the installation before changing its key mount.')
    try:
        if not target.exists():
            install_unit(mount_name, mount, restart=False)
        else:
            subprocess.run(['systemctl', 'start', mount_name], check=True)
    except subprocess.CalledProcessError:
        raise ValueError('Cannot mount TDE key storage. A Linux kernel supporting tmpfs noswap is required; inspect the mount unit journal.') from None
    verify_mount(directory(config))


def install_loader(config, settings):
    from scripts.deployment.ingress_service import install_unit
    _, _, name, loader = units(config, settings)
    install_unit(name, loader)


def stop_loader(config):
    name = 'rokorag-tde-' + config['stack'] + '.service'
    if (Path('/etc/systemd/system') / name).exists():
        subprocess.run(['systemctl', 'disable', '--now', name], check=True)


def clear_runtime_key(config):
    path = directory(config)
    name = subprocess.run(['systemd-escape', '--path', '--suffix=mount', str(path)],
                          capture_output=True, text=True, check=True).stdout.strip()
    if (Path('/etc/systemd/system') / name).exists():
        mounted = subprocess.run(['findmnt', '--mountpoint', str(path)], capture_output=True)
        if mounted.returncode == 0:
            verify_mount(path)
            (path / 'tde.keyring').unlink(missing_ok=True)
        subprocess.run(['systemctl', 'disable', '--now', name], check=True)
        (Path('/etc/systemd/system') / name).unlink()
        subprocess.run(['systemctl', 'daemon-reload'], check=True)


VERIFY_DATABASE_SQL = """
SELECT current_setting('pg_tde.wal_encrypt') = 'on'
   AND current_setting('server_encoding') = 'UTF8'
   AND current_setting('default_table_access_method') = 'tde_heap'
   AND current_setting('pg_tde.enforce_encryption') = 'on'
   AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
       JOIN pg_am a ON a.oid=c.relam WHERE c.relkind='r' AND c.relpersistence='p'
       AND n.nspname NOT IN ('pg_catalog', 'information_schema')
       AND n.nspname NOT LIKE 'pg_toast%' AND a.amname <> 'tde_heap');
SELECT pg_tde_verify_default_key();
"""


def verify_database(docker, config):
    containers = docker.run('ps', '-q', '--filter',
        'label=com.docker.swarm.service.name=' + config['stack'] + '_postgres').split()
    if len(containers) != 1:
        raise ValueError('TDE verification requires one running PostgreSQL container.')
    result = docker.run('exec', '--user', 'postgres', containers[0], 'psql', '-XAt',
        '-v', 'ON_ERROR_STOP=1', '-U', config['settings'].get('POSTGRES_USER', 'rokorag'),
        '-d', config['settings'].get('POSTGRES_DB', 'rokorag'), '-c', VERIFY_DATABASE_SQL)
    if result.strip().splitlines()[:1] != ['t']:
        raise ValueError('PostgreSQL TDE/UTF8 verification failed; dependent services were not started.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    from scripts.deployment.docker_operations import load_configuration
    try:
        config = load_configuration(args.config)
        verify_mount(directory(config))
        identity = str(UUID(config['tde']['installation_id']))
        keys = EncryptionKeys(config, identity)
        key = keys.resolve(DATABASE_TDE_KEYRING)
        publish(config, key)
    except EncryptionKeyError as error:
        print(f'TDE {error.operation} failed: {error.category}. Restore the original Native association.', file=sys.stderr)
        return 1
    except Exception:
        # No transport exceptions or key bytes in the system journal.
        print('TDE key retrieval failed. Check Native pairing, connectivity and the noswap mount.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
