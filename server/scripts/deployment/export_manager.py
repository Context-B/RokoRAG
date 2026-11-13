"""Optional exports: durable jobs, scheduling and notifications without Databasus."""
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage
import json
import os
from pathlib import Path
import smtplib
import ssl
import threading
from shared.audit_context import AuditContext
from scripts.deployment.host_audit import record as record_audit
import time
from uuid import UUID

from scripts.deployment import docker_operations as ops, export_storage as storage
from scripts.deployment.backup_store import Store, timestamp
from scripts.deployment.export_engine import Engine
from scripts.deployment.ingress_manager import write
from scripts.deployment.installation_paths import installation_directory


def due(policy, last_attempt, now):
    hour, minute = map(int, policy['hour'].split(':'))
    scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if scheduled > now:
        scheduled -= timedelta(days=1)
    return not last_attempt or datetime.fromisoformat(last_attempt) < scheduled


class Manager:
    def __init__(self, settings):
        self.settings = Path(settings)
        self.config = ops.load_configuration(self.settings)
        self.store = Store(installation_directory(self.config['stack']) / 'backup-exports')
        self.paths = storage.paths(self.config)
        self.root = Path(self.paths['staging_path'])
        self.export_path = self.paths['export_path']
        from scripts.deployment.export_remote import Remote
        self.remote = Remote(self.store)
        self.busy = threading.Lock()
        self.checked_at = 0

    def identity(self):
        return str(UUID(self.config['tde']['installation_id']))

    def check_storage(self, force=False):
        if not force and time.monotonic() - self.checked_at < 2:
            return
        profile = self.store.get('storage', {})
        if (profile.get('staging_path') != str(self.root) or
                storage.inspect(self.root) != profile.get('staging_filesystem')):
            raise storage.ExportError('Local staging is unavailable or changed. Rerun setup after restoring storage.')
        info = self.root.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise storage.ExportError('Staging must be root-owned and not group/world writable.')
        pending = self.root / '.pending'
        if pending.is_symlink() or not pending.is_dir() or pending.stat().st_dev != info.st_dev:
            raise storage.ExportError('Local pending-package directory is missing or replaced.')
        self.checked_at = time.monotonic()

    def storage_ready(self):
        health = self.store.get('storage_health', {})
        return bool(health.get('ready') and health.get('checked_at') and
            datetime.now(timezone.utc) - datetime.fromisoformat(health['checked_at']) < timedelta(minutes=10))

    def export_operation(self, action, **values):
        profile = self.store.get('storage', {})
        if profile.get('export_path') != self.export_path or not profile.get('export_filesystem'):
            raise storage.ExportError('Export storage is not enrolled. Rerun setup.')
        return self.remote.call(dict(action=action, path=self.export_path,
            expected=profile['export_filesystem'], **values), timeout=86400 if action == 'deliver' else 30)

    def provision_storage(self):
        previous = self.store.get('storage', {})
        changing = previous.get('staging_path', str(self.root)) != str(self.root) or previous.get('export_path', self.export_path) != self.export_path
        staging_ready = False
        try:
            if not changing and (self.store.active() or self.store.get('active_work')) and previous.get('staging_filesystem'):
                self.check_storage(True)
                return True  # Idempotent setup must not disturb work or omit its bind.
            if self.store.active() or self.store.get('active_work') or (changing and self.store.get('pending_delivery')):
                raise storage.ExportError('Finish or recover pending backup work before changing storage.')
            if changing:
                previous = {}  # Explicit path change; do not move/delete previous exports.
            self.root.mkdir(parents=True, mode=0o711, exist_ok=True)
            filesystem = storage.inspect(self.root)
            old = previous.get('staging_filesystem') or previous.get('filesystem')
            if old and old != filesystem:
                raise storage.ExportError('Staging filesystem identity changed; automatic adoption refused.')
            os.chown(self.root, 0, 0); os.chmod(self.root, 0o711)
            pending = self.root / '.pending'
            if pending.is_symlink():
                raise storage.ExportError('Pending package directory cannot be a symbolic link.')
            pending.mkdir(mode=0o700, exist_ok=True)
            os.chown(pending, 0, 0); os.chmod(pending, 0o700)
            import tempfile
            with tempfile.TemporaryFile(dir=self.root) as probe:
                probe.write(b'probe'); probe.flush(); os.fsync(probe.fileno())
            profile = dict(staging_path=str(self.root), staging_filesystem=filesystem,
                           export_path=self.export_path, export_filesystem=previous.get('export_filesystem'))
            self.store.put('storage', profile)
            staging_ready = True
            default_export = storage.directory(self.config) / 'exports'
            if self.export_path == str(default_export):
                default_export.mkdir(parents=True, mode=0o700, exist_ok=True)
            expected = previous.get('export_filesystem') or previous.get('filesystem')
            result = self.remote.call(dict(action='probe', path=self.export_path, expected=expected))
            profile['export_filesystem'] = result['filesystem']
            self.store.put('storage', profile)
            self.store.put('storage_health', dict(ready=True, checked_at=timestamp(), error=''))
        except Exception as error:
            message = str(error) if isinstance(error, storage.ExportError) else 'Backup storage could not be prepared. Check paths, mounts and permissions.'
            self.store.put('storage_health', dict(ready=False, checked_at=timestamp(), error=message))
            print('Backup storage warning: ' + message, flush=True)
        return staging_ready

    def status(self):
        policy = self.store.get('policy', {})
        observation = self.store.get('observation', {})
        reasons = list(observation.get('reasons', []))
        if policy.get('enabled') and (not observation.get('checked_at') or
                datetime.now(timezone.utc) - datetime.fromisoformat(observation['checked_at']) > timedelta(minutes=10)):
            reasons.append('Backup monitoring is stale or has not run.')
        if not self.store.get('smtp'):
            reasons.append('Email alerts are not configured.')
        with self.store.connect() as db:
            history = [dict(row) for row in db.execute('SELECT id,state,stage,message,created_at,updated_at '
                'FROM jobs ORDER BY created_at DESC LIMIT 20')]
        active = self.store.active()
        blocked = ('A backup is already queued or running.' if active else
                   'Finish or cancel the pending delivery first.' if self.store.get('pending_delivery') else
                   'Save your backup encryption and schedule settings first.' if not policy.get('recipient') else
                   'Backup storage is unavailable or its status is stale.' if not self.storage_ready() else
                   'A storage operation is still running.' if self.remote.running() else '')
        return dict(can_backup=not bool(blocked), backup_blocked_reason=blocked,
            can_cancel=bool(active and active['stage'] != 'delivery' and not self.store.get('pending_delivery')),
            cancellation_requested=bool(active and self.store.get('cancel_job') == active['id']),
            state='Enabled' if policy.get('enabled') else 'Not configured / disabled', protected=False,
            policy=policy, storage_ready=self.storage_ready(), export_path=self.export_path,
            staging_path=str(self.root), storage_error=self.store.get('storage_health', {}).get('error', ''),
            staging_free_bytes=observation.get('staging_free_bytes'), pending_delivery=self.store.get('pending_delivery'),
            latest=self.store.get('last_success', {}), job=self.store.latest(), history=history,
            reasons=reasons, free_bytes=observation.get('free_bytes'),
            notification_error=self.store.get('notification_error', ''), recovery_tooling='tde-keyring-supported',
            smtp_configured=bool(self.store.get('smtp')))

    def configure(self, payload):
        policy = storage.validate_policy(payload)
        if policy['enabled']:
            self.check_storage(True)
            if not self.storage_ready():
                raise storage.ExportError('Backup storage is unavailable. Check storage status.')
        self.identity()
        if self.store.active():
            raise ValueError('Wait for the current export before changing policy.')
        prior = self.store.get('policy', {})
        if prior.get('recipient') and policy['recipient'] != prior['recipient']:
            raise ValueError('Changing recipients is deferred until recovery-key lifecycle tooling is available.')
        self.store.put('policy', policy)
        self.store.put('installation_id', self.identity())
        if policy['enabled'] and not prior.get('enabled'):
            self.store.put('enabled_at', timestamp())
        if not self.store.get('last_attempt'):
            self.store.put('last_attempt', timestamp())
        return {'saved': True}

    def configure_smtp(self, value):
        profile = {key: str(value.get(key, '')).strip() for key in ('host', 'username', 'sender', 'recipients', 'mode')}
        profile['port'] = int(value.get('port', 587))
        if (not profile['host'] or any(c in profile['host'] for c in '/\\\r\n\0')
                or not 1 <= profile['port'] <= 65535 or profile['mode'] not in {'starttls', 'tls'}):
            raise ValueError('Specify an SMTP host, port and TLS mode.')
        for address in [profile['sender'], *profile['recipients'].split(',')]:
            if '@' not in address or any(c in address for c in '\r\n\0'):
                raise ValueError('Specify sender and comma-separated recipient email addresses.')
        password = value.get('password', '')
        if password:
            # Same root-owned atomic private-file convention as host TLS credentials.
            write(self.store.root / 'smtp-password', password, 0o600)
        self.store.put('smtp', profile)
        return {'saved': True}

    def email(self, subject, body):
        profile = self.store.get('smtp')
        if not profile:
            return False
        message = EmailMessage()
        message['Subject'] = 'RokoRAG backup exports: ' + subject
        message['From'] = profile['sender']
        message['To'] = profile['recipients']
        message.set_content(body + '\nInstallation: ' + self.config['stack'])
        context = ssl.create_default_context()
        factory = smtplib.SMTP_SSL if profile['mode'] == 'tls' else smtplib.SMTP
        kwargs = {'context': context} if profile['mode'] == 'tls' else {}
        try:
            with factory(profile['host'], profile['port'], timeout=15, **kwargs) as client:
                if profile['mode'] == 'starttls':
                    client.starttls(context=context)
                if profile['username']:
                    client.login(profile['username'], (self.store.root / 'smtp-password').read_text())
                client.send_message(message)
            self.store.put('notification_error', '')
            return True
        except Exception:
            self.store.put('notification_error', 'Email delivery failed. Check SMTP settings and test again.')
            return False

    def operation(self, action, payload, *, audit_context=None):
        if action == 'status':
            return self.status()
        context = audit_context or AuditContext.system()
        event = {'backup': 'backup.start', 'cancel-backup': 'backup.cancel',
                 'cancel-delivery': 'backup.cancel'}.get(action, 'backup.configure')
        recovery = action in {'cancel-backup', 'cancel-delivery', 'disable'}
        record_audit(self.config, context, event, 'attempt', 'REQUESTED', action, required=not recovery)
        try:
            result = self._operation(action, payload, context)
        except Exception:
            record_audit(self.config, context, event, 'failed', 'OPERATION_DID_NOT_COMPLETE', action, required=False)
            raise
        record_audit(self.config, context, event, 'succeeded', 'COMPLETED', action, required=not recovery)
        return result

    def _operation(self, action, payload, audit_context):
        if action == 'status':
            return self.status()
        if action == 'cancel-backup':
            active = self.store.active()
            if not active or active['stage'] == 'delivery' or self.store.get('pending_delivery'):
                raise ValueError('No cancellable backup is running. Delivery must finish before cancelling its pending package.')
            if payload.get('job_id') != active['id']:
                raise ValueError('The active backup changed. Refresh status before cancelling.')
            self.store.put('cancel_job', active['id'])
            return {'cancellation_requested': True}
        if action == 'disable':
            policy = self.store.get('policy', {})
            policy['enabled'] = False
            self.store.put('policy', policy)
            return {'saved': True}
        if not self.busy.acquire(blocking=False):
            raise ValueError('Another export operation is in progress.')
        try:
            if action == 'configure':
                return self.configure(payload)
            if action == 'provision-storage':
                self.provision_storage()
                return {'saved': True}
            if action == 'smtp':
                return self.configure_smtp(payload)
            if action == 'test-notification':
                if not self.email('Test notification', 'Backup export email delivery test.'):
                    raise ValueError('Test email failed or SMTP is not configured.')
                return {'sent': True}
            if action == 'backup':
                readiness = self.status()
                if not readiness['can_backup']:
                    raise storage.ExportError(readiness['backup_blocked_reason'])
                if not self.store.get('policy', {}).get('recipient'):
                    raise ValueError('Configure an age recipient and storage first.')
                self.check_storage(True)
                if self.store.get('pending_delivery') or not self.storage_ready():
                    raise storage.ExportError('Finish pending delivery or restore storage before starting another backup.')
                return {'id': self.store.enqueue('backup', {}, audit_context=audit_context)}
            if action == 'cancel-delivery':
                self.cancel_delivery()
                return {'cancelled': True}
            raise ValueError('Unknown backup export action.')
        finally:
            self.busy.release()

    def run_pending(self):
        if not self.busy.acquire(blocking=False):
            return
        try:
            job = self.store.active()
            pending = self.store.get('pending_delivery')
            if pending:
                attempted = self.store.get('delivery_attempt')
                if not attempted or datetime.now(timezone.utc) - datetime.fromisoformat(attempted) >= timedelta(minutes=5):
                    self.deliver_pending(pending)
                return
            if not job:
                return
            if self.store.get('cancel_job') == job['id']:
                self.store.progress(job['id'], 'cancelled', 'Backup cancelled before starting.', 'failed')
                self.store.put('last_attempt', timestamp())
                return
            self.store.put('last_attempt', timestamp())
            self.store.progress(job['id'], 'starting', 'Checking backup storage and PostgreSQL.')
            try:
                record_audit(self.config, self.store.audit_context(job['id']), 'backup.create', 'attempt', 'REQUESTED', job['id'])
                from shared.native_enrollment import installation_lock
                # Serialize with setup/reset/pairing; protects source and key lifecycle.
                with installation_lock(installation_directory(self.config['stack']) / 'identity'):
                    self.config = ops.load_configuration(self.settings)
                    docker = ops.Docker(self.config)
                    ops.verify_installation_engine(docker, self.config, self.settings)
                    if self.store.get('installation_id') != self.identity():
                        raise ValueError('Installation changed; explicitly reconfigure backup exports.')
                    from scripts.deployment.export_engine import cleanup_work
                    interrupted = self.store.get('active_work')
                    if interrupted:
                        self.check_storage(True)
                        cleanup_work(docker, self.root, interrupted)
                        self.store.put('active_work', None)
                    policy = self.store.get('policy')
                    policy['previous_size'] = self.store.get('last_success', {}).get('size', 0)
                    def check_backup(force=False):
                        self.check_storage(force)
                        if not force and self.store.get('cancel_job') == job['id']:
                            raise storage.ExportError('Backup cancelled by administrator.')
                    result = Engine(docker, self.config, self.root, policy, self.identity(),
                        lambda stage, message: self.store.progress(job['id'], stage, message), check_backup,
                        lambda value: self.store.put('active_work', value),
                        lambda value: self.store.put('pending_delivery', dict(value, job_id=job['id'])),
                        audit_context=self.store.audit_context(job['id'])).run()
                self.store.put('last_package', result)
                record_audit(self.config, self.store.audit_context(job['id']), 'backup.create', 'succeeded', 'COMPLETED', job['id'])
                self.deliver_pending(self.store.get('pending_delivery'))
            except Exception as error:
                # Transport exceptions may contain credentials. Persist a safe diagnostic.
                message = str(error) if isinstance(error, storage.ExportError) else (
                    'Backup export failed. Check storage capacity, mount identity, PostgreSQL and TDE availability.')
                self.store.put('last_failure', message)
                self.store.progress(job['id'], self.store.latest().get('stage', 'failed'), message, 'failed')
                record_audit(self.config, self.store.audit_context(job['id']), 'backup.create', 'failed', 'OPERATION_DID_NOT_COMPLETE', job['id'], required=False)
        finally:
            self.busy.release()

    def deliver_pending(self, pending):
        self.store.put('delivery_attempt', timestamp())
        identity = pending['job_id']
        self.store.progress(identity, 'delivery', 'Delivering encrypted package; local copy retained until verified.')
        try:
            record_audit(self.config, self.store.audit_context(identity), 'backup.deliver', 'attempt', 'REQUESTED', identity)
            self.check_storage(True)
            if self.store.get('active_work'):
                from shared.native_enrollment import installation_lock
                from scripts.deployment.export_engine import cleanup_work
                with installation_lock(installation_directory(self.config['stack']) / 'identity'):
                    cleanup_work(ops.Docker(self.config), self.root, self.store.get('active_work'))
                    self.store.put('active_work', None)
            if pending['installation_id'] != self.identity():
                raise storage.ExportError('Pending package belongs to the previous installation. Cancel it before creating new backups.')
            source = self.root / '.pending' / pending['name']
            if source.parent != self.root / '.pending' or source.is_symlink():
                raise storage.ExportError('Pending package path is invalid.')
            result = self.export_operation('deliver', source=str(source), name=pending['name'],
                size=pending['size'], sha256=pending['sha256'], installation_id=pending['installation_id'],
                policy=self.store.get('policy'))
            self.store.put('last_success', dict(pending, exported_at=timestamp(), completed_at=timestamp()))
            source.unlink(missing_ok=True)
            self.store.put('pending_delivery', None)
            self.store.put('last_failure', result.get('warning', ''))
            self.store.progress(identity, 'complete', 'Encrypted export verified and published.', 'completed')
            record_audit(self.config, self.store.audit_context(identity), 'backup.deliver', 'succeeded', 'COMPLETED', identity, required=False)
        except Exception as error:
            message = str(error) if isinstance(error, storage.ExportError) else 'Export delivery failed; encrypted local package retained for retry.'
            self.store.put('last_failure', message)
            self.store.progress(identity, 'delivery', message, 'failed')
            record_audit(self.config, self.store.audit_context(identity), 'backup.deliver', 'failed', 'OPERATION_DID_NOT_COMPLETE', identity, required=False)

    def cancel_delivery(self):
        if self.remote.running():
            raise storage.ExportError('Cannot cancel while a remote filesystem worker may still be active.')
        pending = self.store.get('pending_delivery')
        if pending:
            self.check_storage(True)
            source = self.root / '.pending' / pending['name']
            if source.parent != self.root / '.pending' or source.is_symlink():
                raise storage.ExportError('Invalid pending package path.')
            source.unlink(missing_ok=True)
            self.store.put('pending_delivery', None)
            self.store.progress(pending['job_id'], 'cancelled', 'Administrator cancelled pending delivery.', 'failed')

    def monitor(self):
        now = datetime.now(timezone.utc)
        policy = self.store.get('policy', {})
        reasons, free, staging_free = [], None, None
        try:
            import shutil
            self.check_storage(True)
            staging_free = shutil.disk_usage(self.root).free
            if policy.get('recipient'):
                if staging_free < storage.reserve(self.root, policy):
                    reasons.append('Local staging is below the configured free-space reserve.')
            if not self.remote.running():
                result = self.export_operation('status', policy=policy if policy.get('recipient') else None)
                free = result['free_bytes']
                self.store.put('storage_health', dict(ready=True, checked_at=timestamp(), error=''))
                if policy.get('recipient') and free < max(policy['reserve_gib'] * storage.GIB,
                        result.get('total_bytes', 0) * policy['reserve_percent'] / 100):
                    reasons.append('Export destination is below the configured free-space reserve.')
        except Exception as error:
            message = str(error) if isinstance(error, storage.ExportError) else 'Backup storage is unavailable; check host paths and permissions.'
            reasons.append(message)
            self.store.put('storage_health', dict(ready=False, checked_at=timestamp(), error=message))
        if self.store.get('last_failure'):
            reasons.append(self.store.get('last_failure'))
        completed = self.store.get('last_success', {}).get('completed_at') or self.store.get('enabled_at')
        if policy.get('enabled') and (not completed or now - datetime.fromisoformat(completed) > timedelta(hours=26)):
            reasons.append('Backup export overdue: no completed export within 26 hours.')
        if self.store.get('pending_delivery'):
            reasons.append('Encrypted package is awaiting delivery; further backups are paused.')
        self.store.put('observation', dict(checked_at=now.isoformat(), reasons=reasons, free_bytes=free, staging_free_bytes=staging_free))
        previous = self.store.get('alert', {})
        signature = '\n'.join(reasons)
        changed = signature != previous.get('signature', '')
        reminder = bool(signature) and (not previous.get('sent_at') or
            now - datetime.fromisoformat(previous['sent_at']) >= timedelta(days=1))
        if changed or reminder:
            if self.email('Attention required' if reasons else 'Export monitoring recovered',
                          signature or 'Previously reported export issues have cleared.'):
                self.store.put('alert', dict(signature=signature, sent_at=now.isoformat()))
        if policy.get('enabled') and due(policy, self.store.get('last_attempt'), now) and not self.store.active() and not self.store.get('pending_delivery'):
            self.store.enqueue('backup', {}, audit_context=AuditContext.system())
