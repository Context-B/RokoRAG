"""Serialized, resumable backup configuration and measured Databasus status."""
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import threading

from scripts.deployment import backups, docker_operations as operations
from scripts.deployment.backup_status import evaluate
from scripts.deployment.backup_storage import S3, validate_s3
from scripts.deployment.backup_store import Store, timestamp
from scripts.deployment.databasus_api import Client, DockerTransport, physical_policy
from scripts.deployment.installation_paths import installation_directory


def contains(actual, expected):
    """Compare writable fields while ignoring API-owned metadata, not differences."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and contains(actual[key], value)
                                               for key, value in expected.items())
    return actual == expected


class Manager:
    def __init__(self, settings, *, store=None, client_factory=None, remote_factory=None):
        self.settings = Path(settings)
        self.config = operations.load_configuration(self.settings)
        self.store = store or Store(installation_directory(self.config['stack']) / 'backups')
        self.docker = operations.Docker(self.config)
        self.client_factory = client_factory
        self.remote_factory = remote_factory
        self.busy = threading.Lock()

    def client(self):
        credentials = self.store.get('credentials', {})
        if self.client_factory:
            return self.client_factory(credentials)
        operations.verify_installation_engine(self.docker, self.config, self.settings)
        task = backups.container(self.docker, self.config['stack'], 'databasus')
        return Client(DockerTransport(self.docker, task), credentials.get('api', {}))

    def status(self):
        document = self.store.get('state', {})
        document['job'] = self.store.latest()
        result = evaluate(document)
        from scripts.deployment.backup_mount import directory
        configuration = self.store.get('configuration', {})
        result.update(mount_path=str(directory(self.config)), storage_type=configuration.get('storage', {}).get('type'),
                      hour=configuration.get('hour', '02:00'), days=configuration.get('days', 7),
                      has_recovery_key=bool(self.store.get('recipient')), key_verified=document.get('key_verified') is True,
                      package=document.get('package', {}))
        return result

    def remote(self, storage):
        if self.remote_factory:
            return self.remote_factory(storage)
        if storage['type'] == 'MOUNTED':
            from scripts.deployment.backup_mount import Mounted
            return Mounted(self.config, storage['identity'])
        return S3(storage)

    def enqueue(self, action, payload):
        if action not in {'configure', 'backup', 'test-notification', 'verify', 'connect', 'package'}:
            raise ValueError('Unknown backup operation.')
        if not isinstance(payload, dict):
            raise ValueError('Invalid backup request.')
        if action == 'configure':
            payload = self.validate_configuration(payload)
            if payload['storage']['type'] == 'MOUNTED':
                from scripts.deployment.backup_mount import inspect
                payload['storage']['identity'] = inspect(self.config)
            previous = self.store.get('configuration', {}).get('storage')
            if previous and previous != payload['storage']:
                raise ValueError('Changing an enrolled backup destination requires a recovery migration; the existing backups were preserved.')
        elif action == 'connect':
            if (set(payload) != {'email', 'password'} or not all(isinstance(value, str) and value for value in payload.values())
                    or len(payload['email']) > 320 or len(payload['password']) > 4096):
                raise ValueError('Supply the existing Databasus account email and password.')
        elif payload:
            raise ValueError('This operation does not accept parameters.')
        return dict(id=self.store.enqueue(action, payload), accepted=True)

    @staticmethod
    def validate_configuration(payload):
        storage = payload.get('storage')
        if not isinstance(storage, dict):
            raise ValueError('Select S3 or an administrator-managed network mount.')
        if storage.get('type') == 'MOUNTED':
            storage = dict(type='MOUNTED')
        elif storage.get('type', 'S3') == 'S3':
            storage = validate_s3(storage)
        else:
            raise ValueError('Direct SFTP is not supported. Use S3 or an administrator-managed network mount.')
        hour, days = payload.get('hour', '02:00'), payload.get('days', 7)
        physical_policy('pending', hour, days)
        notifier = payload.get('notifier', {})
        if notifier.get('type') != 'WEBHOOK':
            raise ValueError('A notification webhook is required.')
        from urllib.parse import urlsplit
        url = str(notifier.get('webhookUrl', ''))
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise ValueError('Use an HTTPS notification webhook.')
        # Preserve the URL privately; never return it in job status or logs.
        notifier = dict(type='WEBHOOK', webhookUrl=url, webhookMethod='POST', headers=[], acceptedCategories=['ALL'])
        return dict(storage=storage, notifier=notifier, hour=hour, days=days)

    def bootstrap(self, client):
        client.check_version()
        private = self.store.get('credentials')
        if private is None:
            private = dict(owner=secrets.token_hex(16), password=secrets.token_urlsafe(40),
                           api=dict(email='rokorag-' + secrets.token_hex(12) + '@backup.invalid',
                                    password=secrets.token_urlsafe(40)))
            # Commit before any remote mutations so retry uses the same identity.
            self.store.put('credentials', private)
        client.credentials = private['api']
        if not client.public('GET', '/sign-in-options')['hasAnyUser']:
            session = client.public('POST', '/users', private['api'] | {'name': 'RokoRAG backup manager'})
            client.token = session['token']
            self.store.put('created_instance', True)
        else:
            client.sign_in()
        # Do not weaken authentication on an existing installation. Fresh
        # instances are private service instances, with registration closed.
        if self.store.get('created_instance'):
            options = client.request('GET', '/instance-settings')
            options.pop('isEmailConfigured', None)
            options['isAllowExternalRegistrations'] = False
            client.request('PUT', '/instance-settings', options)
        state = self.store.get('state', {})
        if not state.get('workspace_id'):
            name = 'RokoRAG ' + private['owner']
            matches = [item for item in client.pages('/workspaces') if item['name'] == name]
            if len(matches) > 1:
                raise ValueError('Ambiguous backup workspace; automatic adoption refused.')
            workspace = matches[0] if matches else client.request('POST', '/workspaces', dict(name=name))
            state['workspace_id'] = workspace['id']
            self.store.put('state', state)
        return private, state

    def ensure_resource(self, client, path, state, key, settings, **extra):
        # Names include a durable installation identifier and a settings digest.
        # A lost HTTP response is reconciled by exact name before retrying POST.
        digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:16]
        name = 'RokoRAG ' + self.store.get('credentials')['owner'] + ' ' + digest
        matches = [item for item in client.pages(path, workspaceId=state['workspace_id']) if item['name'] == name]
        if len(matches) > 1:
            raise ValueError('Ambiguous backup resources; automatic adoption refused.')
        resource = matches[0] if matches else client.request('POST', path, dict(
            workspaceId=state['workspace_id'], name=name, settings=settings, **extra))
        if matches and path == '/databases' and resource.get('notifierIds') != extra.get('notifierIds'):
            resource = client.request('PUT', path + '/' + resource['id'], dict(name=name, settings=settings, **extra))
        state[key] = resource['id']
        self.store.put('state', state)
        return resource

    def configure(self, client, job):
        payload = job['payload']
        if payload['storage']['type'] == 'MOUNTED':
            self.store.progress(job['id'], 'mount', 'Verifying and attaching the enrolled remote filesystem.')
            self.remote(payload['storage']).probe()
            from scripts.deployment.backup_mount import profile_path
            from scripts.deployment.ingress_manager import write
            path = profile_path(self.config)
            if not path.exists():
                task = backups.container(self.docker, self.config['stack'], 'databasus')
                populated = self.docker.run('exec', task, 'sh', '-c',
                    'find /databasus-data/backups -type f -print -quit').strip()
                if populated:
                    raise ValueError('Existing local backups or WAL queues require migration before attaching a mount; nothing was hidden or deleted.')
                write(path, json.dumps(payload['storage']['identity']))
            elif json.loads(path.read_text()) != payload['storage']['identity']:
                raise ValueError('The enrolled backup filesystem has changed.')
            # Only the backup service is replaced; application services keep running.
            # The persisted profile also makes later deployments retain the guard.
            stack, _, assets = operations.render(self.config)
            operations.provision_resources(self.docker, self.config, stack, assets)
            operations.deploy_subset(self.docker, self.config, stack, ['databasus'], 180)
            client = self.client()
        private, state = self.bootstrap(client)
        self.store.progress(job['id'], 'storage', 'Testing remote storage read, write and delete permissions.')
        self.remote(payload['storage']).probe()
        state.update(storage_verified=True, notifier_verified=False, verification={}, package={})
        self.store.put('state', state)
        provider = {'type': 'LOCAL'} if payload['storage']['type'] == 'MOUNTED' else payload['storage']
        self.ensure_resource(client, '/storages', state, 'storage_id', provider)
        self.store.progress(job['id'], 'notifications', 'Testing backup notifications.')
        self.ensure_resource(client, '/notifiers', state, 'notifier_id', payload['notifier'])
        self.test_notification(client, state)
        state['notifier_verified'] = True
        self.store.put('state', state)
        self.store.progress(job['id'], 'database', 'Preparing the restricted PostgreSQL backup account.')
        backups.prepare(self.docker, self.config, private['password'], owner=private['owner'])
        self.ensure_resource(client, '/databases', state, 'database_id', dict(
            type='POSTGRES_PHYSICAL', host='postgres', port=5432, username='rokorag_backup',
            password=private['password'], sslMode='disable', sshTunnel=dict(isEnabled=False),
            backupType='FULL_INCREMENTAL_WAL_STREAM'), notifierIds=[state['notifier_id']])
        policy = physical_policy(state['storage_id'], payload['hour'], payload['days'],
                                 int(self.config['settings'].get('BACKUPS_WAL_LIMIT_MB', '10240')))
        self.store.put('configuration', payload)
        self.store.put('expected_policy', policy)
        client.request('PUT', '/backup-configs/' + state['database_id'], policy)
        state['fingerprint'] = self.fingerprint(policy)
        self.store.put('state', state)
        self.request_backup(client, state)

    def request_backup(self, client, state):
        if not state.get('database_id'):
            raise ValueError('Configure backups first.')
        # Upstream records a scheduler request; it does not mean a backup exists.
        client.request('POST', '/physical-backups', dict(databaseId=state['database_id'], kind='FULL'))

    def fingerprint(self, policy):
        pg = backups.container(self.docker, self.config['stack'], 'postgres')
        image = self.docker.run('inspect', '--format', '{{.Image}}', pg).strip()
        return hashlib.sha256(json.dumps(dict(policy=policy, image=image), sort_keys=True).encode()).hexdigest()

    @staticmethod
    def test_notification(client, state):
        result = client.request('POST', '/notifiers/' + state['notifier_id'] + '/test')
        if result.get('isDelivered') is not True:
            raise ValueError('The notification destination did not accept the test message.')

    def run_pending(self):
        from shared.native_enrollment import installation_lock
        with installation_lock(installation_directory(self.config['stack']) / 'identity'):
            # Refresh deployment settings after acquiring the same lock used by
            # upgrades, so a job cannot redeploy an old service specification.
            self.config = operations.load_configuration(self.settings)
            self.docker = operations.Docker(self.config)
            from scripts.deployment.backup_recovery import resume_databasus
            resume_databasus(self)
            self._run_pending()

    def _run_pending(self):
        if not self.busy.acquire(blocking=False):
            return
        try:
            job = self.store.active()
            if not job:
                return
            self.store.progress(job['id'], 'starting', 'Connecting to the backup service.')
            try:
                client = self.client()
                if job['action'] == 'configure':
                    self.configure(client, job)
                elif job['action'] == 'connect':
                    client.check_version()
                    client.credentials = job['payload']
                    client.sign_in()
                    private = self.store.get('credentials') or dict(owner=secrets.token_hex(16), password=secrets.token_urlsafe(40))
                    private['api'] = job['payload']
                    self.store.put('credentials', private)
                elif job['action'] == 'backup':
                    self.request_backup(client, self.store.get('state', {}))
                elif job['action'] == 'verify':
                    from scripts.deployment.backup_verify import verify
                    state = self.store.get('state', {})
                    state['verification'] = dict(passed=False, started_at=timestamp())
                    self.store.put('state', state)
                    verify(self, client, job)
                elif job['action'] == 'package':
                    from scripts.deployment.backup_recovery import create_package
                    create_package(self, job)
                elif job['action'] == 'test-notification':
                    state = self.store.get('state', {})
                    if not state.get('notifier_id'):
                        raise ValueError('Configure backup notifications first.')
                    self.test_notification(client, state)
                    state['notifier_verified'] = True
                    self.store.put('state', state)
                self.store.progress(job['id'], 'finished', 'Operation completed; recovery verification is checked separately.', 'completed')
            except Exception as error:
                # Exception details can contain SQL, storage keys or webhook URLs.
                # Keep actionable stage evidence without persisting secret text.
                stage = self.store.latest().get('stage', 'starting')
                from scripts.deployment.databasus_api import ApiError
                detail = f' Databasus reported {error.code}.' if isinstance(error, ApiError) else ''
                self.store.progress(job['id'], stage,
                    f'Backup operation failed during {stage}.{detail} Review configuration and retry.', 'failed')
        finally:
            self.busy.release()

    def monitor(self):
        if not self.busy.acquire(blocking=False):
            return
        try:
            state = self.store.get('state', {})
            if not state.get('database_id'):
                return
            observation = dict(checked_at=timestamp(), disk_free_bytes=shutil.disk_usage(self.store.root).free)
            try:
                client = self.client()
                client.check_version()
                storage = self.store.get('configuration', {}).get('storage')
                if storage:
                    self.remote(storage).probe()
                policy = client.request('GET', '/backup-configs/' + state['database_id'])
                observation['drift'] = not contains(policy, self.store.get('expected_policy', {}))
                observation['wal'] = client.request('GET', '/wal-streams/' + state['database_id'] + '/statistics?period=HOUR')
                rows = client.pages('/physical-backups', databaseId=state['database_id'], type='FULL', status='COMPLETED')
                observation['backup'] = next(rows, None)
                state['fingerprint'] = self.fingerprint(self.store.get('expected_policy', {}))
            except Exception:
                observation['error'] = 'The backup service could not be inspected; protection is unverified.'
            state['observation'] = observation
            self.store.put('state', state)
            from scripts.deployment.backup_status import age
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc)
            proof = state.get('verification', {})
            due = age(proof.get('finished_at'), now) > 7 * 86400 or proof.get('fingerprint') != state.get('fingerprint')
            if (due and age(proof.get('started_at'), now) > 86400 and observation.get('backup')
                    and not observation.get('error') and not self.store.active()
                    and observation.get('wal', {}).get('health', {}).get('level') == 'HEALTHY'):
                self.store.enqueue('verify', {})
            elif (self.store.get('recipient') and observation.get('backup') and not observation.get('error')
                  and age(state.get('package', {}).get('created_at'), now) > 86400
                  and not self.store.active() and age(state.get('package_attempt'), now) > 3600):
                state['package_attempt'] = timestamp()
                self.store.put('state', state)
                self.store.enqueue('package', {})
        finally:
            self.busy.release()
