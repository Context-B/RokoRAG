"""Check Native from a disposable container before large image/model transfers."""
import hashlib
import io
import json
import time
import subprocess
import tarfile
import tempfile
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit

from shared.native_enrollment import EnrollmentError, atomic_write


def check(root, docker, config):
    from deployment.swarm.native_credentials import identity_directory
    identity = config['native_pairing']['identity']
    print(f"Checking Native from Docker before application image loading: {identity['endpoint']}", flush=True)
    print(f"Expected TLS identity: {identity['server_name']}; HTTPS endpoint and TCP 7444 will be checked.", flush=True)
    binary = Path(root) / 'deployment/swarm/bin/linux-amd64/secret-entrypoint'
    if not binary.is_file():
        raise EnrollmentError('Native container preflight requires the compiled release launcher. Build the launcher before deployment.')
    content = binary.read_bytes()
    image = 'rokorag-native-preflight:' + hashlib.sha256(content).hexdigest()
    if not docker.inspect('image', image):
        # A static executable in a scratch filesystem: no registry download.
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode='w') as archive:
            entry = tarfile.TarInfo('probe')
            entry.size, entry.mode = len(content), 0o755
            archive.addfile(entry, io.BytesIO(content))
        docker.run('image', 'import', '--platform', 'linux/amd64', '-', image, input=data.getvalue())
    name = 'rokorag-native-preflight-' + uuid4().hex
    hosts = sorted({urlsplit(value).hostname for key, value in config.get('settings', {}).items()
                    if key.endswith('_PUBLIC_URL') and value and urlsplit(value).hostname not in (None, 'localhost', '127.0.0.1', '::1')})
    if hosts:
        result = subprocess.run(docker.command(['run', '--rm', '--network', 'bridge',
            '--read-only', '--cap-drop', 'ALL', '--entrypoint', '/probe', image,
            '--probe-dns', *hosts]), capture_output=True, text=True, timeout=10 + 6 * len(hosts))
        print(result.stdout.strip(), flush=True)
        if result.returncode:
            raise EnrollmentError('Public address check failed inside Docker. Rerun setup and correct the public hostname/IP prompt, '
                                  'or configure DNS reachable by Docker. Host /etc/hosts entries are not inherited by containers.')
    with tempfile.TemporaryDirectory(prefix='rokorag-native-preflight-') as directory:
        path = Path(directory)
        atomic_write(path / 'root.pem', identity['root'])
        for filename in ('client.pem', 'key.pem'):
            atomic_write(path / filename, (identity_directory(config) / filename).read_bytes())
        try:
            result = subprocess.run(docker.command([
                'run', '--rm', '--name', name, '--network', 'bridge', '--read-only',
                '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                '--mount', f'type=bind,source={path},target=/identity,readonly',
                '--entrypoint', '/probe', image, '--probe-native',
                identity['endpoint'], identity['server_name']]), capture_output=True, text=True, timeout=45)
            # Probe output contains only addresses, TLS diagnostics, and HTTP status.
            if result.stdout:
                print(result.stdout.strip(), flush=True)
            if result.returncode:
                if not result.stdout and result.stderr:
                    print('Docker could not start the connectivity probe: ' + result.stderr.strip()[:2000], flush=True)
                raise EnrollmentError('Native is not reachable with the saved identity from a container. '
                                      'Application images have not been loaded and services have not been deployed. '
                                      'Correct the Native address/DNS, firewall, or pairing indicated above and rerun setup.')
            check_gateway(root, docker, config, image, path)
        except subprocess.TimeoutExpired:
            raise EnrollmentError(f"Native container connectivity check timed out: {identity['endpoint']}") from None
        finally:
            try:
                subprocess.run(docker.command(['rm', '-f', name]), capture_output=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                print(f'Could not confirm cleanup of temporary probe container {name}.', flush=True)


def check_gateway(root, docker, config, probe_image, path):
    """Test the generated Envoy data path before importing the application payload."""
    from deployment.swarm.native_credentials import gateway_document
    from scripts.deployment.release_artifacts import is_release, read_manifest, file_checksum, bundled_references
    root = Path(root)
    image = json.loads((root / 'deployment/swarm/stack.template.json').read_text())['services']['native-gateway']['image']
    if is_release(root):
        manifest = read_manifest(root)
        artifact = manifest['images']['native-gateway']['default']
        image = artifact['reference']
        if manifest.get('imageDelivery') == 'registry-v1':
            from scripts.deployment import image_sources
            from scripts.deployment.installation_paths import installation_directory
            image = image_sources.resolve(artifact, image_sources.receipt(root, installation_directory(config['stack'])))
            from scripts.deployment.release_artifacts import verify_registry_image
            verify_registry_image(docker, image)
        if image in bundled_references(manifest) and not docker.inspect('image', image):
            metadata = manifest.get('imageArchive', {}).get('gateway', {})
            archive = (root / metadata.get('path', '')).resolve()
            if not archive.is_relative_to(root.resolve()) or not archive.is_file() or file_checksum(archive) != metadata.get('sha256'):
                raise EnrollmentError('Release lacks a verified gateway bootstrap archive. Rebuild this bundle.')
            print('Loading the small Native gateway image for the early connection check.', flush=True)
            docker.run('image', 'load', '--input', str(archive))
            if not docker.inspect('image', image):
                raise EnrollmentError('Native gateway image reference is missing after loading the bootstrap archive.')
    if not docker.inspect('image', image):
        print('Fetching the Native gateway image for the early connection check.', flush=True)
        docker.run('pull', '--platform', 'linux/amd64', image)
    atomic_write(path / 'envoy.yaml', gateway_document(config['native_pairing']['identity']))
    atomic_write(path / 'native_certificate', (path / 'client.pem').read_bytes())
    atomic_write(path / 'native_key', (path / 'key.pem').read_bytes())
    name = 'rokorag-gateway-check-' + uuid4().hex
    network = name + '-net'
    created = False
    try:
        docker.run('network', 'create', network)
        created = True
        docker.run('run', '-d', '--name', name, '--network', network, '--user', '0:0',
                   '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                   '--entrypoint', '/usr/local/bin/envoy',
                   '--mount', f'type=bind,source={path},target=/run/secrets,readonly',
                   image, '-c', '/run/secrets/envoy.yaml')
        # Envoy needs a moment to initialize DNS and listeners, not a long readiness wait.
        for attempt in range(3):
            gateway = docker.inspect('container', name)
            state = (gateway or {}).get('State', {})
            if not state.get('Running'):
                raise EnrollmentError('Temporary Native gateway exited before its connection check '
                                      f"(status={state.get('Status', 'missing')}, exit={state.get('ExitCode', 'unknown')}). "
                                      'The direct Native TLS check passed; this is a gateway startup failure, not Native DNS or pairing.')
            result = subprocess.run(docker.command(['run', '--rm', '--network', network,
                '--read-only', '--cap-drop', 'ALL', '--entrypoint', '/probe', probe_image,
                '--probe-gateway', f'http://{name}:7445']), capture_output=True, text=True, timeout=40)
            if result.returncode == 0:
                print(result.stdout.strip(), flush=True)
                return
            # A failed acknowledgement may follow a successful write. Never
            # repeat the audit submission automatically while waiting for Envoy.
            if 'Native audit check failed:' in result.stdout:
                break
            if attempt < 2:
                time.sleep(1)
        print(result.stdout.strip(), flush=True)
        logs = subprocess.run(docker.command(['logs', '--tail', '100', name]), capture_output=True, text=True, timeout=10)
        for line in (logs.stdout + logs.stderr).splitlines():
            if line.startswith('Native upstream='):
                print(line, flush=True)
        raise EnrollmentError('Native gateway or audit verification failed before application image loading. '
                              'The direct TLS probe succeeded. Follow the routing, authorization or Windows recording diagnostic above; '
                              'replace pairing only if the saved identity was rejected.')
    finally:
        docker.run('rm', '-f', name, check=False)
        if created:
            docker.run('network', 'rm', network, check=False)
