"""Host-side backup contracts, failure handling and readiness boundaries."""
from datetime import datetime, timezone, timedelta
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.deployment.backup_manager import Manager, contains
from scripts.deployment.backup_status import evaluate
from scripts.deployment.backup_store import Store
from scripts.deployment.backup_storage import S3, validate_s3
from scripts.deployment.databasus_api import ApiError, Client, physical_policy
from scripts.deployment.backups import managed_role_sql


class BackupContracts(unittest.TestCase):
    def test_notification_http_success_is_not_delivery(self):
        """
        GIVEN the backup manager case configured with client.
        WHEN Manager.test_notification() runs.
        THEN notification HTTP success is not delivery.
        """
        client = Mock()
        client.request.return_value = {'isDelivered': False, 'error': 'secret goes here'}
        with self.assertRaisesRegex(ValueError, 'did not accept'):
            Manager.test_notification(client, {'notifier_id': 'id'})

    def test_jobs_survive_restart_and_serialize_without_disclosing_payloads(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN db.execute() runs.
        THEN restarted.active()['id'] equals identity and
          restarted.active()['payload']['password'] equals 'do-not-disclose'.
        """
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            identity = store.enqueue('configure', {'password': 'do-not-disclose'})
            with self.assertRaisesRegex(ValueError, 'in progress'):
                store.enqueue('backup', {})
            store.progress(identity, 'storage', 'Testing storage.')
            restarted = Store(directory)
            self.assertEqual(restarted.active()['id'], identity)
            self.assertEqual(restarted.active()['payload']['password'], 'do-not-disclose')
            self.assertNotIn('payload', restarted.latest())
            restarted.progress(identity, 'storage', 'Storage unavailable.', 'failed')
            self.assertIsNone(restarted.active())
            with restarted.connect() as db:
                self.assertEqual(db.execute('SELECT payload FROM jobs').fetchone()[0], '{}')
            restarted.enqueue('backup', {})

    def test_auth_refresh_retries_only_unauthorized_once(self):
        """
        GIVEN the backup manager case configured with transport and client.
        WHEN client.request() runs.
        THEN auth refresh retries only unauthorized once.
        """
        transport = Mock(side_effect=[{'token': 'first'}, ApiError(401, 'unauthenticated'),
                                     {'token': 'second'}, {'items': []}])
        client = Client(transport, {'password': 'private'})
        self.assertEqual(client.request('GET', '/workspaces'), {'items': []})
        self.assertEqual(transport.call_args.args[-1], 'second')
        transport = Mock(side_effect=[{'token': 'first'}, ApiError(403, 'permission_denied')])
        with self.assertRaises(ApiError):
            Client(transport, {}).request('GET', '/workspaces')
        self.assertEqual(transport.call_count, 2)

    def test_mfa_is_not_silently_disabled(self):
        """
        GIVEN the backup manager case configured with transport.
        WHEN Client(transport, {}).request() runs.
        THEN mfa is not silently disabled.
        """
        transport = Mock(return_value={'outcome': 'CODE_REQUIRED'})
        with self.assertRaisesRegex(ValueError, 'interactive sign-in'):
            Client(transport, {}).request('GET', '/workspaces')
        self.assertEqual(transport.call_count, 1)

    def test_pagination_and_repeated_cursor(self):
        """
        GIVEN the backup manager case configured with client.
        WHEN client.pages() runs.
        THEN list() equals [1, 2] and 'after=next' appears in
          client.request.call_args.args[1].
        """
        client = Client(Mock(), {})
        client.request = Mock(side_effect=[{'items': [1], 'nextCursor': 'next'}, {'items': [2]}])
        self.assertEqual(list(client.pages('/workspaces')), [1, 2])
        self.assertIn('after=next', client.request.call_args.args[1])
        client.request = Mock(return_value={'items': [], 'nextCursor': 'same'})
        with self.assertRaisesRegex(ValueError, 'repeated'):
            list(client.pages('/workspaces'))

    def test_policy_keeps_preceding_daily_base_chain(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN physical_policy() runs.
        THEN policy keeps preceding daily base chain.
        """
        policy = physical_policy('storage')
        self.assertEqual(policy['settings']['retention']['chainsCount'], 8)
        self.assertEqual(policy['encryption'], 'ENCRYPTED')
        self.assertIn('WAL_GAP', policy['settings']['notificationTriggers'])
        for hour in ('2:00', '24:00', '02:00\n'):
            with self.assertRaises(ValueError):
                physical_policy('storage', hour)
        for days in (True, 0, 6, 366):
            with self.assertRaises(ValueError):
                physical_policy('storage', days=days)

    def test_api_metadata_does_not_hide_policy_drift(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN contains() runs.
        THEN API metadata does not hide policy drift.
        """
        self.assertTrue(contains({'id': 'a', 'settings': {'enabled': True, 'stats': 1}}, {'settings': {'enabled': True}}))
        self.assertFalse(contains({'settings': {'enabled': False}}, {'settings': {'enabled': True}}))

    def test_role_retry_requires_persisted_owner_and_escapes_password(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN managed_role_sql() runs.
        THEN role retry requires persisted owner and escapes password.
        """
        sql = managed_role_sql("a-long-password-'$rokorag$", 'a' * 32)
        self.assertIn('pg_advisory_xact_lock', sql)
        self.assertIn('shobj_description', sql)
        self.assertIn('IS DISTINCT FROM', sql)
        self.assertIn('DO $rokorag_$', sql)
        self.assertIn("''$rokorag$", sql)
        self.assertNotIn('ALTER ROLE', sql)


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        stamp = self.now.isoformat()
        self.state = dict(database_id='db', fingerprint='image-and-policy', storage_verified=True,
            notifier_verified=True, key_verified=True, recovery_bootstrap_verified=True,
            package=dict(verified=True, created_at=stamp),
            verification=dict(passed=True, finished_at=stamp, fingerprint='image-and-policy'),
            observation=dict(checked_at=stamp, disk_free_bytes=10 * 1024**3,
                backup=dict(completedAt=stamp), wal=dict(latestRestorableAt=stamp,
                    health=dict(level='HEALTHY'), current=dict(slotWalStatus='reserved'))))

    def test_all_checks_required(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN evaluate() runs.
        THEN evaluate(self.state, self.now)['protected'] is true and evaluate(state,
          self.now)['protected'] is false.
        """
        self.assertTrue(evaluate(self.state, self.now)['protected'])
        for field in ('storage_verified', 'notifier_verified', 'key_verified', 'verification', 'package', 'recovery_bootstrap_verified'):
            state = self.state.copy()
            state.pop(field)
            self.assertFalse(evaluate(state, self.now)['protected'], field)

    def test_manual_proof_is_not_protection(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN evaluate() runs.
        THEN manual proof is not protection.
        """
        self.assertEqual(evaluate({'setup': {'scheduled': True}, 'drill': {'application_checks_passed': True}})['state'], 'Not configured')

    def test_clock_skew_stale_monitoring_drift_and_wal_loss_fail_closed(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN evaluate() runs.
        THEN evaluate(state, self.now)['state'] equals 'Degraded'.
        """
        for change in ({'checked_at': 'invalid'}, {'checked_at': (self.now + timedelta(hours=1)).isoformat()},
                       {'drift': True}, {'disk_free_bytes': 0}, {'error': 'Unavailable'},
                       {'wal': {'latestRestorableAt': (self.now - timedelta(seconds=301)).isoformat()}}):
            state = self.state | {'observation': self.state['observation'] | change}
            self.assertEqual(evaluate(state, self.now)['state'], 'Degraded')

    def test_lag_warning_precedes_failure(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN evaluate() runs.
        THEN evaluate(self.state, self.now)['warnings'] is true.
        """
        self.state['observation']['wal']['latestRestorableAt'] = (self.now - timedelta(seconds=200)).isoformat()
        self.assertTrue(evaluate(self.state, self.now)['warnings'])

    def test_image_or_policy_change_requires_new_verification(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN evaluate() runs.
        THEN image or policy change requires new verification.
        """
        self.state['fingerprint'] = 'changed'
        self.assertFalse(evaluate(self.state, self.now)['protected'])


class StorageTests(unittest.TestCase):
    def config(self):
        return dict(s3Bucket='bucket', s3Region='region', s3AccessKey='key', s3SecretKey=' secret ',
                    s3Prefix='installation', s3Endpoint='https://s3.example.com')

    def test_credentials_and_verified_tls(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN validate_s3() runs.
        THEN result['s3SecretKey'] equals ' secret ' and result['isSkipTlsVerify'] is
          false.
        """
        result = validate_s3(self.config())
        self.assertEqual(result['s3SecretKey'], ' secret ')
        self.assertFalse(result['isSkipTlsVerify'])
        for url in ('http://s3.example.com', 'https://user:pass@s3.example.com', 'https://s3.example.com/?query=x'):
            with self.assertRaises(ValueError):
                validate_s3(self.config() | {'s3Endpoint': url})

    def test_probe_cleans_up_on_corrupt_read(self):
        """
        GIVEN the backup manager case configured with client.
        WHEN S3(self.config(), client=client).probe() runs.
        THEN client.delete_object receives the expected call.
        """
        client = Mock()
        client.get_object.return_value = {'Body': io.BytesIO(b'corrupt')}
        with self.assertRaisesRegex(ValueError, 'different'):
            S3(self.config(), client=client).probe()
        client.delete_object.assert_called_once()

    def test_arbitrary_object_names_are_rejected(self):
        """
        GIVEN the backup manager fixtures used by this case.
        WHEN self.config() runs.
        THEN arbitrary object names are rejected.
        """
        storage = S3(self.config(), client=Mock())
        for name in ('../secret', '/root', 'path/file', ''):
            with self.assertRaises(ValueError):
                storage.key(name)
