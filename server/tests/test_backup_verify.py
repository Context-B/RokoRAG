"""Recovery archives cannot write beyond their isolated work directory."""
import io
from pathlib import Path
import tarfile
import tempfile
import unittest

from scripts.deployment.backup_verify import extract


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
