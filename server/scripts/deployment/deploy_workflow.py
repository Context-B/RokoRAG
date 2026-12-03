# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Deployment operations in dependency order, shared by setup, update and repair.

The injected operations object owns Docker commands and resource implementations.
It is deliberately not imported here, avoiding command-module dependency cycles.
"""
import json
import sys
import time
from dataclasses import dataclass, field

from .requests import DeploymentRequest
from .workflow import Step, run, when, Outcome


@dataclass
class DeploymentFacts:
    swarm: dict = field(default_factory=dict)
    service_drift: list[str] = field(default_factory=list)
    changes_required: bool | None = None


@dataclass
class DeploymentChoices:
    config: dict = field(default_factory=dict, repr=False)
    selected_identity: str | None = None


class DeploymentWorkflow:
    def __init__(self, request: DeploymentRequest, operations):
        self.request = request
        self.ops = operations
        self.started = time.monotonic()
        self.facts = DeploymentFacts()
        self.choices = DeploymentChoices()
        self.package = None
        self.containers = []
        self.stack = {}
        self.builds = []
        self.assets = {}

    def run(self):
        """Run the requested deployment and return its exit code, enabling editing before any setup question."""
        if not self.request.yes and self.request.operation in {'setup', 'update', 'repair', 'engine', 'gpu'}:
            from scripts.deployment.restore_inputs import enable_line_editing
            enable_line_editing()
        if self.request.operation in {'setup', 'update', 'repair'}:
            import os
            if os.name == 'nt':
                raise self.ops.DeploymentError('Use the Linux Docker host for protocol 3 deployment; WSL evaluation is deferred.')
            if os.geteuid() != 0:
                raise self.ops.DeploymentError('Run deployment as root on the Linux Docker host (sudo).')
            from shared.native_enrollment import installation_lock
            from scripts.deployment.installation_paths import installation_directory
            settings = self.ops.read_settings(self.request.config)
            with installation_lock(installation_directory(settings['stack']) / 'identity'):
                from scripts.setup.https import prepare
                while True:
                    prepare(self.request.config, unattended=self.request.yes)
                    from scripts.setup.backup_storage import prepare as prepare_backup_paths
                    prepare_backup_paths(self.request.config, unattended=self.request.yes)
                    result = run(self.steps()).exit_code
                    if not getattr(self, 'restart_requested', False):
                        return result
                    from dataclasses import replace
                    self.__init__(replace(self.request, operation='setup'), self.ops)
                    self.restart_requested = False
        return run(self.steps(), preview=self.request.operation == 'plan').exit_code

    def steps(self):
        changed = lambda: when(self.facts.changes_required)
        return [
            Step('utilities', self.utilities, mutates=False),
            Step('configuration', self.configuration, mutates=False),
            Step('summary and approval', self.summary_and_approval, mutates=False),
            Step('save choices', self.save_choices, mutates=True),
            Step('connection', self.connection, mutates=False),
            Step('swarm ready', self.swarm_ready, mutates=True),
            Step('Native enrollment', self.enrollment, mutates=True),
            Step('Native container connectivity', self.native_connectivity, mutates=True),
            Step('processing choices', self.processing_choices, mutates=True),
            Step('backup storage', self.backup_storage, mutates=True),
            Step('render stack', self.render_stack, mutates=False),
            Step('resource plan', self.resource_plan, mutates=False),
            Step('infrastructure', self.infrastructure, mutates=True),
            Step('images', self.images, mutates=True),
            Step('resources', self.resources, mutates=True),
            Step('deployment approval', self.deployment_approval, mutates=True),
            Step('TDE key retrieval', self.tde, mutates=True),
            Step('database', self.database, mutates=True),
            Step('monitoring', self.monitoring, lambda: when(
                False if not self.choices.config['observability'] else self.facts.changes_required), mutates=True),
            Step('providers', self.providers, changed, mutates=True),
            Step('consumers', self.consumers, changed, mutates=True),
            Step('services', self.services, changed, mutates=True),
            Step('identity maintenance', self.identity_maintenance,
                 lambda: when(None if self.request.operation == 'plan' else True), mutates=True,
                 remedy='Run scripts/deploy.py identity-recovery --status on the deployment host. '
                        'Human sign-in is unaffected; automated identity setup, policy and recovery need host access.'),
            Step('verification', self.verification,
                 lambda: when(None if self.request.operation == 'plan' else True)),
            Step('administrator account', self.administrator_account, mutates=True),
            Step('record and cleanup', self.record_and_cleanup, mutates=True),
        ]

    def utilities(self):
        from scripts.deployment.release_artifacts import is_release, verify_files
        if is_release(self.ops.ROOT):
            if self.request.rebuild:
                raise self.ops.DeploymentError('--rebuild is unavailable in release bundles. Use a source checkout for development builds.')
            try:
                verify_files(self.ops.ROOT)
            except ValueError as error:
                raise self.ops.DeploymentError(str(error)) from error
        if self.request.operation == 'engine':
            if self.request.yes or not sys.stdin.isatty():
                raise self.ops.DeploymentError('Docker engine selection is interactive. Run scripts/deploy.py engine without --yes.')
            from deployment.swarm.docker_target import configure
            configure(self.request.config)
            return 0
        if self.request.operation == 'gpu':
            if self.request.yes:
                raise self.ops.DeploymentError('GPU selection is interactive; run scripts/deploy.py gpu without --yes.')
            from deployment.swarm.gpu import GpuUnavailable, configure
            self.choices.config = self.ops.read_settings(self.request.config, identity_mode=self.ops.saved_chat_identity(self.request.config) or 'native_single_user')
            print(f'Configuring devices on Docker target {self.ops.docker_target_label(self.choices.config)}.')
            document = json.loads(self.request.config.read_text(encoding='utf-8'))
            try:
                document['settings'] = configure(self.ops.Docker(self.choices.config), document['settings'])
            except GpuUnavailable as error:
                print(f'GPU integration not found: {error}', flush=True)
                print('GPU choices were not changed; deployments will use CPU until integration is available.', flush=True)
                return 0
            self.ops.write_json(self.request.config, document)
            print(f'GPU choices saved to {self.request.config}. Services were not restarted.\nGPU access and CUDA execution will be checked during deployment.')
            return 0
        if self.request.operation == 'explain':
            if not self.request.setting:
                raise self.ops.DeploymentError('Specify a setting, for example: scripts/deploy.py explain KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME')
            print(f'{self.request.setting}\n{self.ops.setting_help(self.request.setting)}\nEdit: {self.request.config}')
            return 0

    def configuration(self):
        self.saved = self.ops.state_path(self.request.config)
        if self.request.config.exists():
            current_identity = self.ops.saved_chat_identity(self.request.config)
            self.choices.selected_identity = self.ops.choose_chat_identity(current_identity, self.request.chat_identity, unattended=self.request.yes) if self.request.operation in {'setup', 'update', 'repair', 'plan'} else current_identity or 'native_single_user'
            self.choices.config = self.ops.load_configuration(self.request.config, identity_mode=self.choices.selected_identity)
        else:
            raise self.ops.DeploymentError('Deployment settings are missing. Run setup.ps1 or the platform setup script to create them.')
        if self.request.native_integration == 'enable':
            self.choices.config['native_agent'] = True
            self.choices.config['settings']['NATIVE_AGENT_CLIENT_MODE'] = 'grpc'
        if self.request.chat_auth:
            self.choices.config['settings']['MCP_AUTH_MODE'] = self.request.chat_auth
        self.ops.validate_config(self.choices.config)
        self.package = None

    def enrollment(self):
        if self.choices.config.get('native_agent'):
            from deployment.swarm.native_credentials import identity_directory
            from .native_setup import NativeSetup
            saved_identity = (identity_directory(self.choices.config) / 'identity.json').exists()
            if not NativeSetup(self).run(self.prepare_native,
                    offer_choices=self.request.operation == 'setup' and saved_identity and not self.request.native_endpoint,
                    endpoint=self.request.native_endpoint):
                return Outcome.CANCELLED

    def prepare_native(self):
        from deployment.swarm.native_credentials import prepare
        prepare(self.docker, self.choices.config)
        self.ops.save_state(self.saved, self.choices.config)

    def native_connectivity(self):
        if self.choices.config.get('native_agent'):
            from scripts.deployment.native_preflight import check
            from .native_setup import NativeSetup
            first = True
            def verify():
                nonlocal first
                if not first:
                    self.prepare_native()
                first = False
                check(self.ops.ROOT, self.docker, self.choices.config)
            if not NativeSetup(self).run(verify):
                return Outcome.CANCELLED
            print('Native connection verified from Docker: HTTPS, gateway HTTP/gRPC and confirmed audit recording passed.', flush=True)

    def summary_and_approval(self):
        descriptions = {'update': 'Check the existing application for changes and apply any needed updates.', 'setup': 'Prepare the Docker application using the supplied settings and credentials.', 'repair': 'Check and restore missing deployment resources using the supplied credentials.', 'plan': 'Preview the Docker service configuration without deploying it.', 'status': 'Show the current Docker services and completed setup jobs.'}
        print(f'{self.request.operation}: {descriptions[self.request.operation]}\n', flush=True)
        print(f"Application environment: {self.choices.config['settings'].get('APP_ENV', 'unspecified')} (selected by settings.APP_ENV).", flush=True)
        print('MCP search service: ' + ('enabled (internal port 8025)' if self.choices.config['settings'].get('MCP_ENABLED') == 'true' else 'disabled'), flush=True)
        print('Database encryption uses a unique installation keyring stored in Native.', flush=True)
        print('Encrypted backup exports and in-place restore are available. Recovery on a replacement installation is deferred.', flush=True)
        print(f"Docker connection: {self.ops.docker_target_label(self.choices.config)} | Application Stack name: {self.choices.config['stack']}", flush=True)
        print(f"Native Service connection: {('enabled' if self.choices.config['native_agent'] else 'disabled')} | Logs and monitoring (SigNoz): {('enabled' if self.choices.config['observability'] else 'disabled')}\n", flush=True)
        if self.saved.exists():
            print(f'Previous deployment record: {self.saved.resolve()}', flush=True)
            print('It records image versions, data-volume identities, secret names/checksums,\nand completed setup jobs. It contains no password values.\nCurrent settings and source files are compared with this record to decide\nwhat needs rebuilding or restarting.\n', flush=True)
        if not self.saved.exists() and self.request.operation not in {'plan', 'setup'}:
            raise self.ops.DeploymentError('No installation state exists for this settings file. Restore the saved installation state before updating this installation.')
        if self.request.operation in {'setup', 'update', 'repair'}:
            print('Next: check Docker access and saved credentials, reuse or build the required\nDocker images, and check data volumes and configuration files.\n', flush=True)
            print('You will see which services need changing and be asked again before deployment.\nIf nothing changed, only health checks and old-container cleanup are needed.\n', flush=True)
            if self.request.rebuild:
                print('--rebuild will rebuild local application images even if source inputs are unchanged.', flush=True)
            print('Cleanup removes stopped containers replaced by newer ones in this application.\nRunning containers, one-time jobs, and data volumes are preserved.\n', flush=True)
            if not self.ops.confirm_continue(self.request.yes):
                print('Cancelled before preparation; no deployment changes made.', flush=True)
                return Outcome.CANCELLED

    def save_choices(self):
        if self.request.operation in {'setup', 'update', 'repair'}:
            if self.request.native_integration == 'enable' or self.request.chat_auth or (self.ops.saved_chat_identity(self.request.config) != self.choices.selected_identity):
                document = json.loads(self.request.config.read_text(encoding='utf-8'))
                if self.request.native_integration == 'enable':
                    if not document['native_agent']:
                        print('Native Agent integration: enabling in deployment settings.', flush=True)
                    document['native_agent'] = True
                    document['settings']['NATIVE_AGENT_CLIENT_MODE'] = 'grpc'
                for key in ('MCP_AUTH_MODE', 'MCP_IDENTITY_MODE'):
                    if key in self.choices.config['settings']:
                        document['settings'][key] = self.choices.config['settings'][key]
                self.ops.write_json(self.request.config, document)

    def connection(self):
        if self.saved.with_suffix('.factory-reset.json').exists():
            raise self.ops.DeploymentError('A factory reset is incomplete. Rerun stop.py --mode reset before deployment.')
        self.docker = self.ops.Docker(self.choices.config)
        self.ops.verify_installation_engine(self.docker, self.choices.config, self.request.config)
        if self.request.operation == 'status':
            print(self.docker.run('stack', 'services', self.choices.config['stack']))
            if self.choices.config['completed_jobs']:
                print('Completed one-shot jobs (0 running replicas expected): ' + ', '.join(sorted(self.choices.config['completed_jobs'])))
            return 0

    def processing_choices(self):
        """Persist processing choices before rendering the stack, retaining saved defaults on reruns."""
        if self.request.operation in {'setup', 'update', 'repair'}:
            settings = self.choices.config['settings']
            saved_audio = settings.get('DOCLING_AUDIO_ENABLED')
            audio = saved_audio or 'false'
            if self.request.yes:
                if saved_audio is None and self.choices.config.get('service_fingerprints'):
                    raise self.ops.DeploymentError('Choose DOCLING_AUDIO_ENABLED=true or false in settings before an unattended upgrade; previous releases included audio.')
            else:
                print('Docling audio transcription uses a separate image and prepares the Whisper tiny model (about 72 MiB).', flush=True)
                default = 'Y/n' if audio == 'true' else 'y/N'
                while True:
                    answer = input(f'Enable Docling audio transcription? [{default}]: ').strip().lower()
                    if answer in {'', 'y', 'yes', 'n', 'no'}:
                        if answer:
                            audio = 'true' if answer in {'y', 'yes'} else 'false'
                        break
                    print('Enter y or n, or press Enter to keep the default.')
            if audio != saved_audio:
                document = json.loads(self.request.config.read_text(encoding='utf-8'))
                document['settings']['DOCLING_AUDIO_ENABLED'] = audio
                self.ops.write_json(self.request.config, document)
                settings['DOCLING_AUDIO_ENABLED'] = audio
            if not self.request.yes:
                from deployment.swarm.gpu import GpuUnavailable, configure
                try:
                    selected = configure(self.docker, self.choices.config['settings'])
                except GpuUnavailable as error:
                    if not any((self.choices.config['settings'].get(service + '_GPU_UUID') for service in ('DOCLING', 'FASTEMBED'))):
                        print(f'GPU integration not found: {error}', flush=True)
                        print('Deploying Docling and FastEmbed on CPU.', flush=True)
                    selected = self.choices.config['settings']
                from deployment.swarm.concurrency import configure as configure_concurrency
                selected = configure_concurrency(selected)
                if selected != self.choices.config['settings']:
                    document = json.loads(self.request.config.read_text(encoding='utf-8'))
                    document['settings'] = selected
                    self.ops.write_json(self.request.config, document)
                    self.choices.config['settings'] = selected
            from deployment.swarm.gpu import deployment_settings
            self.choices.config['settings'] = deployment_settings(self.docker, self.choices.config['settings'])

    def render_stack(self):
        self.stack, self.builds, self.assets = self.ops.render(self.choices.config)
        if self.request.operation == 'plan':
            path = self.saved.with_name(self.saved.stem + '.preview.json')
            self.ops.write_json(path, self.stack)
            print(f'Non-secret stack preview: {path}')

    def backup_storage(self):
        if sys.platform.startswith('linux'):
            from scripts.deployment.export_manager import Manager
            self.choices.config['_backup_staging_ready'] = Manager(self.request.config).provision_storage()

    def resource_plan(self):
        from scripts.deployment.resource_plan import resolve, describe
        plan = resolve(self.ops.ROOT, None if self.request.operation == 'plan' else self.docker, self.choices.config, self.stack)
        describe(plan)
        if self.request.operation != 'plan':
            self.ops.write_json(self.saved.with_name('resources.plan.json'), plan)
            if not self.ops.confirm_continue(self.request.yes):
                return Outcome.CANCELLED

    def swarm_ready(self):
        swarm = json.loads(self.docker.run('info', '--format', '{{json .Swarm}}'))
        if swarm['LocalNodeState'] == 'inactive' and self.request.operation == 'setup':
            self.docker.run('swarm', 'init')
            swarm = json.loads(self.docker.run('info', '--format', '{{json .Swarm}}'))
        if not swarm.get('ControlAvailable'):
            raise self.ops.DeploymentError(f"Selected Docker context '{self.choices.config['docker_context']}' must be an unlocked Swarm manager")
        nodes = self.docker.run('node', 'ls', '-q').split()
        if len(nodes) != 1:
            raise self.ops.DeploymentError('This development profile requires one Swarm node; multi-node image distribution is not configured')
        self.facts.swarm = swarm

    def infrastructure(self):
        self.docker.run('node', 'update', '--label-add', f"rokorag.installation={self.choices.config['stack']}", self.facts.swarm['NodeID'])
        if self.request.operation == 'setup':
            from scripts.deployment.swarm_credentials import initialize
            initialize(self.docker, self.choices.config, self.stack, self.saved)
        print(f"Checking {len(self.stack['secrets'])} saved Swarm secret references.", flush=True)
        self.ops.verify_secrets(self.docker, self.choices.config, self.stack)
        self.ops.save_state(self.saved, self.choices.config)

    def images(self):
        from scripts.deployment.release_artifacts import is_release
        print('Selecting prebuilt release images.' if is_release(self.ops.ROOT) else
              ('Checking source/build inputs and locally cached images.' if not self.request.rebuild else 'Explicit rebuild requested: rebuilding local application images with Docker layer caching.'), flush=True)
        image_started = time.monotonic()
        self.ops.build_images(self.docker, self.choices.config, self.stack, self.builds, rebuild=self.request.rebuild, verbose=self.request.verbose)
        if self.choices.config['settings'].get('FASTEMBED_GPU_UUID'):
            device = self.choices.config['settings']['FASTEMBED_GPU_UUID']
            print('Verifying FastEmbed CUDA execution before replacing services.', flush=True)
            print(self.docker.run('run', '--rm', '-e', f'NVIDIA_VISIBLE_DEVICES={device}', '-e', f'CUDA_VISIBLE_DEVICES={device}', '-e', 'FASTEMBED_DEVICE=cuda', '--entrypoint', 'python', self.stack['services']['fastembed']['image'], '-m', 'fastembed_service.accelerator'), flush=True)
        if self.choices.config['settings'].get('DOCLING_GPU_UUID'):
            device = self.choices.config['settings']['DOCLING_GPU_UUID']
            print('Verifying CUDA execution in the Docling image before replacing services.', flush=True)
            wrapper = (self.ops.ROOT / 'deployment/docling/bounded_app.py').read_text()
            probe = wrapper[wrapper.index('def verify_accelerator():'):].split('\napp =')[0]
            print(self.docker.run('run', '--rm', '--runtime=nvidia', '-e', f'NVIDIA_VISIBLE_DEVICES={device}', '-e', f'CUDA_VISIBLE_DEVICES={device}', '-e', 'DOCLING_DEVICE=cuda:0', '--entrypoint', 'python', self.stack['services']['docling']['image'], '-c', 'import os\n' + probe), flush=True)
        print(f'Image checks/preparation finished in {time.monotonic() - image_started:.1f}s', flush=True)

    def resources(self):
        if sys.platform.startswith('linux'):
            from scripts.deployment.ingress_service import install
            install(self.request.config)
            from scripts.deployment.export_service import install as install_exports
            install_exports(self.request.config)
        from shared.docling_models import ROOT as model_root, prepare
        model_root.mkdir(parents=True, exist_ok=True)
        print('Preparing persistent OCR language supplement (8.6 MiB); verified cache entries are reused.', flush=True)
        prepare('rapidocr-latin')
        if self.choices.config['settings'].get('DOCLING_AUDIO_ENABLED') == 'true':
            print('Preparing persistent Whisper tiny model; completed downloads are reused.', flush=True)
            last_report = [0]
            def progress(state, count, total):
                if time.monotonic() - last_report[0] >= 5 or state in {'verifying', 'ready', 'failed'}:
                    print(f'Whisper tiny: {state}, {count/1024**2:.1f}/{total/1024**2:.1f} MiB', flush=True)
                    last_report[0] = time.monotonic()
            prepare('whisper-tiny', progress=progress)
        print('Checking persistent volumes and versioned Swarm configuration files.', flush=True)
        self.ops.provision_resources(self.docker, self.choices.config, self.stack, self.assets)
        self.ops.save_state(self.saved, self.choices.config)
        self.docker.run('stack', 'config', '-c', '-', input=json.dumps(self.stack).replace('$', '$$'))

    def deployment_approval(self):
        compose_ids = self.docker.run('ps', '-q', '--filter', 'label=com.docker.compose.project=rokorag').split()
        compose_ids += self.docker.run('ps', '-q', '--filter', 'label=com.docker.compose.project=rokorag-signoz').split()
        self.containers = json.loads(self.docker.run('inspect', *compose_ids)) if compose_ids else []
        if self.containers:
            raise self.ops.DeploymentError('Conflicting non-Swarm application containers are running. Stop them before deploying this Swarm installation.')
        self.service_drift = self.ops.live_service_drift(self.docker, self.choices.config, self.stack)
        self.facts.service_drift = self.service_drift
        self.facts.changes_required = not self.ops.unchanged(self.choices.config, self.stack) or bool(self.service_drift)
        if not self.ops.unchanged(self.choices.config, self.stack) or self.service_drift:
            changed_services = [name for name, service in self.stack['services'].items() if (self.choices.config['completed_jobs'] if name in self.ops.JOBS else self.choices.config.get('service_fingerprints', {})).get(name) != self.ops.digest(json.dumps(service, sort_keys=True))]
            print('Ready to deploy. Changed services/jobs: ' + (', '.join(changed_services) or 'none'), flush=True)
            if self.service_drift:
                print('Missing or scaled services to restore: ' + ', '.join(self.service_drift), flush=True)
            if not self.ops.confirm_continue(self.request.yes):
                print('Deployment cancelled; prepared images and resources are retained. Running services were not changed.', flush=True)
                return Outcome.CANCELLED

    def tde(self):
        from scripts.deployment.tde import prepare
        prepare(self)

    def database(self):
        return self.prepare_database()

    def prepare_database(self):
        from scripts.deployment.tde import verify_database
        if not self.facts.changes_required:
            if self.choices.config.get('native_pairing'):
                self.tde_operation = 'wait for PostgreSQL'
                self.ops.wait_services(self.docker, [self.choices.config['stack'] + '_postgres'], self.request.timeout)
                verify_database(self.docker, self.choices.config)
                self.tde_operation = 'run one-time-db-migrate'
                self.ops.run_job(self.docker, self.choices.config, self.stack, 'one-time-db-migrate', self.request.timeout)
                self.tde_operation = 'verify PostgreSQL encryption after migration'
                verify_database(self.docker, self.choices.config)
            return
        self.ops.remove_replaced_services(self.docker, self.choices.config, self.stack)
        for removed in set(self.choices.config.get('service_fingerprints', {})) - set(self.stack['services']):
            del self.choices.config['service_fingerprints'][removed]
        self.tde_operation = 'start PostgreSQL'
        self.ops.deploy_subset(self.docker, self.choices.config, self.stack, ['postgres'], self.request.timeout)
        verify_database(self.docker, self.choices.config)
        self.tde_operation = 'run one-time-db-migrate'
        self.ops.run_job(self.docker, self.choices.config, self.stack, 'one-time-db-migrate', self.request.timeout)
        self.tde_operation = 'verify PostgreSQL encryption after migration'
        verify_database(self.docker, self.choices.config)
        self.ops.save_state(self.saved, self.choices.config)

    def monitoring(self):
        if self.choices.config['observability']:
            self.ops.deploy_subset(self.docker, self.choices.config, self.stack, ['keeper'], self.request.timeout)
            self.ops.run_job(self.docker, self.choices.config, self.stack, 'one-time-clickhouse-user-scripts', self.request.timeout)
            self.ops.deploy_subset(self.docker, self.choices.config, self.stack, ['clickhouse'], self.request.timeout)
            self.ops.run_job(self.docker, self.choices.config, self.stack, 'one-time-signoz-schema-migrator', self.request.timeout)
            self.ops.deploy_subset(self.docker, self.choices.config, self.stack, ['signoz', 'otel-collector'], self.request.timeout)
            self.ops.save_state(self.saved, self.choices.config)

    def providers(self):
        providers = ['rabbitmq', 'keycloak', 'fastembed', 'docling', 'docling-model-worker']
        if 'docling-audio' in self.stack['services']:
            providers.append('docling-audio')
        self.ops.deploy_subset(self.docker, self.choices.config, self.stack, providers, self.request.timeout)
        self.ops.save_state(self.saved, self.choices.config)

    def consumers(self):
        self.ops.deploy_subset(self.docker, self.choices.config, self.stack, ['bifrost', 'oauth2-proxy', 'signoz-authz'], self.request.timeout)
        if self.choices.config['native_agent']:
            self.ops.deploy_subset(self.docker, self.choices.config, self.stack, sorted(self.ops.NATIVE & self.stack['services'].keys()), self.request.timeout)
        self.ops.save_state(self.saved, self.choices.config)

    def services(self):
        self.names = [n for n in self.stack['services'] if n not in self.ops.JOBS]
        self.ops.deploy_subset(self.docker, self.choices.config, self.stack, self.names, self.request.timeout)

    def verification(self):
        from scripts.deployment.tde import verify_database
        if not self.facts.changes_required:
            print('No deployment needed: service definitions and completed setup jobs match the last successful deployment.', flush=True)
            print('Verifying the running services and enabled Native Agent connection before reporting success.', flush=True)
        names = [name for name in self.stack['services'] if name not in self.ops.JOBS]
        self.ops.wait_services(self.docker, [self.choices.config['stack'] + '_' + name for name in names], self.request.timeout)
        verify_database(self.docker, self.choices.config)
        if self.choices.config['native_agent']:
            from deployment.swarm.native_credentials import verify_network
            verify_network(self.docker, self.choices.config)
        self.ops.verify_native_configuration(self.docker, self.choices.config)
        self.ops.verify_native(self.docker, self.choices.config)
        self.ops.verify_keycloak_audit(self.docker, self.choices.config)
        if self.choices.config.get('ingress'):
            from scripts.deployment.ingress_manager import Manager
            manager = Manager(self.request.config)
            if manager.document('setup-identity', {}).get('pending'):
                manager.reconcile_identity(self.docker)
                manager.save('setup-identity', {'pending': False})
            manager.verify(self.choices.config['ingress'])
            manager.save('job', {'state': 'active', 'message': 'HTTPS is active.',
                                'revision': self.choices.config['ingress']['revision']})

    def identity_maintenance(self):
        from scripts.deployment.identity_maintenance import initialize
        initialize(self.docker, self.choices.config)

    def administrator_account(self):
        from scripts.setup.administrator import ensure_administrator
        ensure_administrator(self.docker, self.choices.config, unattended=self.request.yes)
        from scripts.deployment.identity_maintenance import install_timer
        install_timer(self.choices.config, self.request.config)

    def record_and_cleanup(self):
        document = json.loads(self.request.config.read_text(encoding='utf-8'))
        obsolete = {'ROKORAG_CHAT_ISSUER', 'ROKORAG_CHAT_TUNNEL_ID', 'ROKORAG_CHAT_REDIRECT_URI'}
        if any(key in document.get('settings', {}) for key in obsolete):
            for key in obsolete:
                document['settings'].pop(key, None)
            self.ops.write_json(self.request.config, document)
            print('Removed obsolete OpenAI tunnel settings from installation configuration.', flush=True)
        if self.facts.changes_required:
            self.ops.save_state(self.saved, self.choices.config)
            self.ops.write_json(self.saved.with_name('stack.deployed.json'), self.stack)
        self.ops.cleanup_replaced_containers(self.docker, self.choices.config, self.stack)
        # A verified update also resumes an installation previously stopped.
        self.saved.with_suffix('.stopped.json').unlink(missing_ok=True)
        if self.facts.changes_required:
            print(f"Swarm deployment ready in {time.monotonic() - self.started:.1f}s: {self.choices.config['settings'].get('CONSOLE_PUBLIC_URL', '')}")
        else:
            print(f'No changes; no services restarted ({time.monotonic() - self.started:.1f}s)')
        return 0
