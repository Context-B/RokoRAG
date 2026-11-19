"""SMB input syntax, independent of host mounts and network access."""
import unittest

from scripts.deployment.backup_smb import credentials, smb_location


class SmbInputTests(unittest.TestCase):
    def test_share_roots_and_nested_directories(self):
        """
        GIVEN the backup smb fixtures used by this case.
        WHEN smb_location() runs.
        THEN smb_location() equals dict().
        """
        for unc, source, directory in (
            (r'\\server\share', '//server/share', ''),
            (r'\\nas.example.test\Backup Share\Daily Copies\database',
             '//nas.example.test/Backup Share', 'Daily Copies/database'),
            (r'\\192.168.1.20\backup\data', '//192.168.1.20/backup', 'data'),
        ):
            with self.subTest(unc=unc):
                self.assertEqual(smb_location(unc), dict(unc=unc, source=source, subdirectory=directory))

    def test_malformed_locations(self):
        """
        GIVEN the backup smb case configured with invalid.
        WHEN smb_location() runs.
        THEN ValueError is raised.
        """
        invalid = [None, 1, '', '//server/share', r'C:\backup', r'\server\share',
                   r'\\server', r'\\\share', '\\\\server\\', r'\\server\\folder',
                   '\\\\server\\share\\', r'\\server\share\.', r'\\server\share\..',
                   r'\\server\share\folder.', '\\\\server\\share\\folder ']
        invalid += ['\\\\server\\share\\bad' + char + 'folder' for char in '/:*?"<>|\x00\t\r\n\x7f']
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                smb_location(value)

    def test_credentials_preserve_password_and_optional_domain(self):
        """
        GIVEN the backup smb case configured with password.
        WHEN credentials() runs.
        THEN credentials() equals f'username=backup/npassword={password}/ndomain=/n' and
          credentials() equals the expected value.
        """
        password = '  secret,=;#\\!  '
        self.assertEqual(credentials('backup', password),
                         f'username=backup\npassword={password}\ndomain=\n')
        self.assertEqual(credentials('backup', password, 'EXAMPLE'),
                         f'username=backup\npassword={password}\ndomain=EXAMPLE\n')

    def test_invalid_credentials_do_not_leak_values(self):
        """
        GIVEN the backup smb fixtures used by this case.
        WHEN credentials() runs.
        THEN ValueError is raised and 'sensitive' is absent from str().
        """
        for field in ('username', 'password', 'domain'):
            for value in (None, 123, 'sensitive\nvalue', 'sensitive\rvalue', 'sensitive\0value'):
                inputs = dict(username='backup', password='private-password', domain='EXAMPLE')
                inputs[field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError) as error:
                    credentials(**inputs)
                self.assertNotIn('sensitive', str(error.exception))
                self.assertNotIn('private-password', str(error.exception))
        for username, password in (('', 'secret'), ('backup', '')):
            with self.assertRaises(ValueError):
                credentials(username, password)
