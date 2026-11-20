"""Recovery archives cannot write beyond their isolated work directory."""
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.deployment.backup_verify import _wait_for_recovery, extract


class RecoveryReadinessTests(unittest.TestCase):
    """Exercise the restored server's recovery status without Docker."""

    def test_readable_standby_can_finish_recovery(self):
        """GIVEN a server that first answers queries while still replaying WAL.
        WHEN the verifier waits for recovery completion.
        THEN the verifier proceeds only after the next probe returns false.
        """
        sql = Mock(side_effect=['t', 'f'])
        with (
            patch('scripts.deployment.backup_verify.time.monotonic', side_effect=[0, 0, 1]),
            patch('scripts.deployment.backup_verify.time.sleep') as sleep,
        ):
            _wait_for_recovery(sql, 'restore-fixture', deadline=2)

        self.assertEqual(sql.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_recovery_still_active_at_deadline_fails(self):
        """GIVEN a server that stays in recovery throughout the time budget.
        WHEN the shared startup and WAL replay deadline expires.
        THEN the verifier reports a timeout before continuing to data checks.
        """
        sql = Mock(return_value='t')
        with (
            patch('scripts.deployment.backup_verify.time.monotonic', side_effect=[0, 0, 1]),
            patch('scripts.deployment.backup_verify.time.sleep'),
            self.assertRaisesRegex(TimeoutError, 'Point-in-time recovery did not finish'),
        ):
            _wait_for_recovery(sql, 'restore-fixture', deadline=1)


class RestoreArchiveTests(unittest.TestCase):
    def archive(self, name, kind=tarfile.REGTYPE, content=b'data'):
        result = io.BytesIO()
        with tarfile.open(fileobj=result, mode='w') as archive:
            info = tarfile.TarInfo(name)
            info.type = kind
            if kind == tarfile.REGTYPE:
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            else:
                info.linkname = '/etc'
                archive.addfile(info)
        result.seek(0)
        return result

    def test_rejects_traversal_links_and_devices(self):
        """
        GIVEN the backup verify fixtures used by this case.
        WHEN extract() runs.
        THEN ValueError is raised.
        """
        with tempfile.TemporaryDirectory() as directory:
            for name, kind in [('../outside', tarfile.REGTYPE), ('/absolute', tarfile.REGTYPE),
                               ('link', tarfile.SYMTYPE), ('hardlink', tarfile.LNKTYPE), ('device', tarfile.CHRTYPE)]:
                with self.assertRaises(ValueError):
                    extract(self.archive(name, kind), Path(directory), 1000)

    def test_enforces_decompressed_size_budget(self):
        """
        GIVEN the backup verify fixtures used by this case.
        WHEN extract() runs.
        THEN ValueError is raised.
        """
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            extract(self.archive('large', content=b'x' * 10000), Path(directory), 100)

    def test_ordinary_file_is_restored(self):
        """
        GIVEN the backup verify fixtures used by this case.
        WHEN extract() runs.
        THEN ordinary file is restored.
        """
        with tempfile.TemporaryDirectory() as directory:
            count = extract(self.archive('full/PG_VERSION', content=b'18\n'), Path(directory), 100)
            self.assertEqual(count, 3)
            self.assertEqual((Path(directory) / 'full/PG_VERSION').read_bytes(), b'18\n')
