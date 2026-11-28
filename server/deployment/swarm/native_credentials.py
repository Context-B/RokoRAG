"""One application identity, held by the gateway and root-owned host maintenance."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from shared.native_enrollment import (EnrollmentError, atomic_write, ensure_controller,
    installation_lock)
from scripts.deployment.installation_paths import installation_directory


CONSUMERS = {'application': ('native-gateway',)}
APPLICATION_CLIENTS = {'console', 'rokorag', 'indexing-worker', 'scan-worker', 'bifrost',
                       'mcp-tunnel-manager', 'native-configuration-worker', 'keycloak-audit-worker'}


def verify_network(docker, config):
    """Network membership is part of deployment configuration, so verify it."""
    network = docker.inspect('network', config['stack'] + '_native_access')
    if not network or network.get('Attachable'):
        raise EnrollmentError('Native access network is missing or permits unmanaged container attachments.')
    allowed = {config['stack'] + '_' + name for name in APPLICATION_CLIENTS | {'native-gateway'}}
    found = False
    for service_id in docker.run('service', 'ls', '-q').split():
        service = docker.inspect('service', service_id)
        spec = service['Spec']
        targets = {item['Target'] for item in spec['TaskTemplate'].get('Networks', [])}
        if network['Id'] not in targets:
            continue
        if spec['Name'] not in allowed:
            raise EnrollmentError('Unexpected service attached to Native access network: ' + spec['Name'])
        if spec['Name'] == config['stack'] + '_native-gateway':
            found = True
            if targets != {network['Id']} or spec.get('EndpointSpec', {}).get('Ports'):
                raise EnrollmentError('Native gateway must have only its private network and no published ports.')
    if not found:
        raise EnrollmentError('Native gateway is not attached to its private network.')


def verify_gateway(docker, config):
    """Observe the deployed gateway from a consumer, without copying its credential."""
    consumers = docker.run('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' +
                           config['stack'] + '_console').split()
    if not consumers:
        raise EnrollmentError('Cannot verify the gateway: Console is not running. Start the application and retry maintenance.')
    check_gateway_transport(lambda program: docker.run('exec', consumers[0], 'python', '-c', program))
    # The same deployed-application checks used by setup include a confirmed audit write.
    from scripts.deployment.docker_operations import verify_native
    verify_native(docker, config)


def check_gateway_transport(execute):
    """Verify HTTP and gRPC reach Native through the gateway from the running Console."""
    program = '''import grpc
from shared.native_gateway import GatewayClient
from grpc_health.v1 import health_pb2, health_pb2_grpc
try:
    status, _ = GatewayClient().exchange('GET', '/controller/v1/storage-sources/recovery')
    print('Native gateway HTTP status:', status, flush=True)
    if status != 200: raise RuntimeError('http')
    with grpc.insecure_channel('native-gateway:7445') as channel:
        result = health_pb2_grpc.HealthStub(channel).Check(health_pb2.HealthCheckRequest(
            service='rokorag.native.v1.AgentControl'), timeout=10)
        if result.status != health_pb2.HealthCheckResponse.SERVING: raise RuntimeError('health')
    print('READY', flush=True)
except Exception as error:
    print('Gateway check failed:', error.code().name if isinstance(error, grpc.RpcError) else type(error).__name__, flush=True)
'''
    output = execute(program)
    if output.strip().splitlines()[-1:] != ['READY']:
        raise EnrollmentError('Native gateway verification failed. Check native-gateway logs for the upstream address and TLS/network failure.')


def identity_directory(config):
    return installation_directory(config['stack']) / 'identity'


def prepare(docker, config):
    if os.name == 'nt' or config.get('wsl_distribution'):
        raise EnrollmentError('Protocol 3 currently supports Windows Native with a separate Linux Docker host. WSL evaluation support is deferred.')
    if os.geteuid() != 0:
        raise EnrollmentError('Run setup or maintenance as root on the Linux Docker host.')
    address = docker.run('context', 'inspect', config['docker_context'], '--format', '{{.Endpoints.docker.Host}}').strip()
    if not address.startswith('unix://'):
        raise EnrollmentError('Run setup on the Linux Docker host using its local Unix socket; remote Docker contexts are not supported for host credential maintenance.')
    directory = identity_directory(config)
    from scripts.deployment.native_compatibility import check_remote
    root = Path(__file__).resolve().parents[2]
    identity = ensure_controller(directory, compatibility=lambda identity: check_remote(root, identity),
                                 refresh_authorization=sys.stdin.isatty())
    # One application key; runtime consumers never mount it.
    metadata = {key: identity[key] for key in ('controller_id', 'instance_id', 'endpoint', 'server_name', 'root_spki_sha256', 'root')}
    metadata['protocol_version'] = 3
    previous = config.get('native_pairing', {})
    config['native_pairing'] = {'protocol_version': 3, 'identity': metadata,
                               'state': 'paired', 'retired_secrets': previous.get('retired_secrets', [])}
    references = {}
    for kind, filename in (('certificate', 'client.pem'), ('key', 'key.pem')):
        content = (directory / filename).read_text()
        digest = hashlib.sha256(content.encode()).hexdigest()
        name = f"{config['stack']}_native_application_{kind}_{digest[:20]}"
        existing = docker.inspect('secret', name)
        if existing is None:
            docker.run('secret', 'create', '--label', 'rokorag.identity=' + config['stack'],
                       '--label', 'rokorag.sha256=' + digest, name, '-', input=content.encode())
            existing = docker.inspect('secret', name)
        if not existing or existing['Spec'].get('Labels', {}).get('rokorag.sha256') != digest:
            raise EnrollmentError('Application credential conflicts with saved identity.')
        references[kind] = name
    config['native_pairing']['credential'] = references
    old = list(previous.get('credential', {}).values())
    for refs in previous.get('roles', {}).values():
        old.extend(refs.values())
    for name in old:
        if name not in references.values() and name not in config['native_pairing']['retired_secrets']:
            config['native_pairing']['retired_secrets'].append(name)
    return metadata


def gateway_document(identity):
    """One TLS upstream identity, application allowlist, no enrollment forwarding."""
    import copy
    import yaml
    root = Path(__file__).resolve().parents[2]
    document = yaml.safe_load((root / 'deployment/native-agent/envoy/gateway.yaml').read_text())
    listener = document['static_resources']['listeners'][0]
    listener['address'] = {'socket_address': {'address': '0.0.0.0', 'port_value': 7445}}
    manager = listener['filter_chains'][0]['filters'][0]['typed_config']
    manager['codec_type'] = 'AUTO'
    manager['scheme_header_transformation'] = {'scheme_to_overwrite': 'https'}
    manager['access_log'] = [{'name': 'envoy.access_loggers.stdout', 'typed_config': {
        '@type': 'type.googleapis.com/envoy.extensions.access_loggers.stream.v3.StdoutAccessLog',
        'log_format': {'text_format_source': {'inline_string':
            'Native upstream=%UPSTREAM_HOST% status=%RESPONSE_CODE% flags=%RESPONSE_FLAGS% transport=%UPSTREAM_TRANSPORT_FAILURE_REASON%\n'}}}}]

    cluster = document['static_resources']['clusters'][0]
    cluster['load_assignment']['endpoints'][0]['lb_endpoints'][0]['endpoint']['address'] = {
        'socket_address': {'address': urlsplit(identity['endpoint']).hostname, 'port_value': 7444}}
    cluster['transport_socket']['typed_config'] = {
        '@type': 'type.googleapis.com/envoy.extensions.transport_sockets.tls.v3.UpstreamTlsContext',
        'sni': identity['server_name'], 'common_tls_context': {
            'alpn_protocols': ['h2'], 'tls_certificates': [{
                'certificate_chain': {'filename': '/run/secrets/native_certificate'},
                'private_key': {'filename': '/run/secrets/native_key'}}],
            'validation_context': {'trusted_ca': {'inline_string': identity['root']},
                'match_typed_subject_alt_names': [{'san_type': 'DNS', 'matcher': {'exact': identity['server_name']}}]}}}
    http = copy.deepcopy(cluster)
    http['name'] = http['load_assignment']['cluster_name'] = 'native_http'
    http['load_assignment']['endpoints'][0]['lb_endpoints'][0]['endpoint']['address']['socket_address']['port_value'] = urlsplit(identity['endpoint']).port or 443
    methods = {
        'Audit': ['Submit'],
        'ProviderCredential': ['Store', 'Status', 'Resolve'],
        'AgentControl': ['GetAgentInfo', 'ListSources'],
        'StorageData': ['WatchFileChanges', 'ListDirectory', 'ScanFiles'],
        'FileAuthorization': ['AuthorizeChatBatch', 'ReadSourceDocument'],
    }
    paths = [f'/rokorag.native.v1.{service}/{method}' for service, values in methods.items() for method in values]
    paths += ['/grpc.health.v1.Health/Check', '/grpc.health.v1.Health/Watch']
    routes = [{'match': {'path': path, 'headers': [{'name': ':method', 'string_match': {'exact': 'POST'}}]},
               'route': {'cluster': cluster['name'], 'timeout': '0s'}} for path in paths]
    routes += [{'match': {'path_separated_prefix': '/controller/v1/storage-sources'},
                'route': {'cluster': 'native_http', 'timeout': '0s'}},
               {'match': {'prefix': '/'}, 'direct_response': {'status': 403}}]
    manager['route_config']['virtual_hosts'][0]['routes'] = routes
    document['static_resources']['clusters'] = [cluster, http]
    document['node']['id'] = 'native-gateway'
    return yaml.safe_dump(document).encode()


def attach_runtime(config, stack, assets):
    if not config.get('native_agent'):
        return
    state = config.get('native_pairing', {})
    if state.get('protocol_version') != 3:
        if config.get('native_agent'):
            raise EnrollmentError('Complete protocol 3 enrollment before rendering Native services.')
        return
    service = stack['services'].get('native-gateway')
    if service is None:
        raise EnrollmentError('This stack lacks the Native gateway. Rerun setup from the matching release.')
    for kind, reference in state['credential'].items():
        key = 'native_application_' + kind
        stack['secrets'][key] = {'external': True, 'name': reference}
        service['secrets'] = [s for s in service.get('secrets', []) if s.get('target') != 'native_' + kind]
        service.setdefault('secrets', []).append({'source': key, 'target': 'native_' + kind,
                                                'uid': '0', 'gid': '0', 'mode': 0o400})
    content = gateway_document(state['identity'])
    name = 'config_' + hashlib.sha256(content).hexdigest()[:20]
    assets[name] = content
    stack['configs'][name] = {'external': True, 'name': config['stack'] + '_' + name}
    service['configs'] = [{'source': name, 'target': '/etc/envoy/workload.yaml'}]


def change_endpoint(config, address):
    from shared.native_enrollment import Client, endpoint
    endpoint(address)
    directory = identity_directory(config)
    identity = json.loads((directory / 'identity.json').read_text())
    candidate = {**identity, 'endpoint': address}
    print(f'Checking saved Native identity at {address}', flush=True)
    Client(candidate, directory).request('GET', 'status')
    atomic_write(directory / 'identity.json', json.dumps(candidate))


def maintain(config_path, *, pair_again=False, native_endpoint=None):
    from scripts.deployment import docker_operations as ops
    config_path = Path(config_path)
    config = ops.load_configuration(config_path)
    previous_protocol = config.get('native_pairing', {}).get('protocol_version')
    if not config.get('native_agent'):
        return
    with installation_lock(identity_directory(config)):
        from scripts.deployment.lifecycle_state import path as stop_record_path
        stopped = stop_record_path(config_path).exists()
        if stopped and not (pair_again or native_endpoint):
            print('Application is stopped; deferring credential maintenance until start.')
            return
        if not pair_again and not (identity_directory(config) / 'identity.json').is_file():
            raise EnrollmentError('No saved controller identity. Run setup interactively; maintenance cannot authorize enrollment.')
        docker = ops.Docker(config)
        ops.verify_installation_engine(docker, config, config_path)
        if pair_again:
            from shared.native_enrollment import replace_controller
            from scripts.deployment.native_compatibility import check_remote
            print('Pair this installation again. Application data and database credentials are preserved.\n'
                  'Create a new code on Native, confirming replacement of the existing application.', flush=True)
            replace_controller(identity_directory(config), compatibility=lambda identity: check_remote(ops.ROOT, identity))
        if native_endpoint:
            change_endpoint(config, native_endpoint)
        prepare(docker, config)
        # Persist pending secret names before changing any running service.
        saved = ops.state_path(config_path)
        ops.save_state(saved, config)
        if stopped:
            print('Native identity saved; application remains stopped. Run deploy.py update with the saved --config to apply it and resume.', flush=True)
            return
        if previous_protocol != 3:
            print('Protocol 3 enrollment saved. Run setup from the new release bundle to deploy its application images.', flush=True)
            return
        deployed = saved.with_name('stack.deployed.json')
        if not deployed.exists():
            print('Native credentials renewed; finish setup before updating application services.', flush=True)
            return
        stack, assets = json.loads(deployed.read_text()), {}
        attach_runtime(config, stack, assets)
        atomic_write(saved.with_name('native-pending-stack.json'), json.dumps(stack))
        ops.provision_resources(docker, config, stack, assets)
        updated = False
        for consumers in CONSUMERS.values():
            for consumer in consumers:
                live = docker.inspect('service', config['stack'] + '_' + consumer) if consumer in stack['services'] else None
                # Explicit stop/scale-to-zero is not a maintenance failure.
                if live and live.get('Spec', {}).get('Mode', {}).get('Replicated', {}).get('Replicas', 1) > 0:
                    ops.deploy_subset(docker, config, stack, [consumer], 900)
                    updated = True
        if updated:
            verify_network(docker, config)
            verify_gateway(docker, config)
        ops.save_state(saved, config)
        atomic_write(deployed, json.dumps(stack))
        saved.with_name('native-pending-stack.json').unlink(missing_ok=True)
        # Keep rollback credentials; only collect secrets absent from current AND rollback specs.
        services = docker.run('service', 'ls', '-q').split()
        used = set()
        for service_id in services:
            service = docker.inspect('service', service_id)
            for spec in ('Spec', 'PreviousSpec'):
                used.update(s['SecretName'] for s in service.get(spec, {}).get('TaskTemplate', {}).get('ContainerSpec', {}).get('Secrets', []))
        retained = []
        for name in config['native_pairing'].get('retired_secrets', []):
            if name in used:
                retained.append(name)
            else:
                docker.run('secret', 'rm', name)
        config['native_pairing']['retired_secrets'] = retained
        ops.save_state(saved, config)


def install_timer(config_path):
    if os.name == 'nt' or os.geteuid() != 0:
        raise EnrollmentError('Linux maintenance must be installed by root.')
    config = json.loads(Path(config_path).read_text())
    name = config['stack']
    installation_directory(name)  # Validate name before using it in unit filenames.
    root = Path(__file__).resolve().parents[2]
    if not str(root).startswith('/opt/rokorag/'):
        raise EnrollmentError('Install the maintenance runtime under /opt/rokorag before registering its timer.')
    unit = f'rokorag-maintain-{name}'
    # ExecStart parses quoted arguments; WorkingDirectory takes the path itself
    # and treats enclosing quotes as literal characters. Escape specifiers in both.
    quote = lambda value: '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'
    service = ('[Unit]\nDescription=Renew RokoRAG Native certificates\nAfter=docker.service network-online.target\nWants=network-online.target\nRequires=docker.service\n'
        '[Service]\nType=oneshot\nUser=root\nUMask=0077\nTimeoutStartSec=30min\n'
        f'WorkingDirectory={str(root).replace("%", "%%")}\nExecStart={quote(root / ".venv/bin/python")} -m scripts.maintain --config {quote(Path(config_path).resolve())}\n')
    timer = f'[Unit]\nDescription=Maintain RokoRAG certificates\n[Timer]\nOnBootSec=2min\nOnUnitActiveSec=1h\nUnit={unit}.service\n[Install]\nWantedBy=timers.target\n'
    atomic_write(Path('/etc/systemd/system') / (unit + '.service'), service)
    atomic_write(Path('/etc/systemd/system') / (unit + '.timer'), timer)
    subprocess.run(['systemctl', 'daemon-reload'], check=True, timeout=30)
    subprocess.run(['systemctl', 'enable', '--now', unit + '.timer'], check=True, timeout=30)
