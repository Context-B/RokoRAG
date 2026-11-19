import json
import tempfile
import unittest
from pathlib import Path

from scripts.setup.target_config import configure


class SetupConfigTests(unittest.TestCase):
    def test_preserves_existing_settings_on_rerun(self):
        """
        GIVEN the setup config fixtures used by this case.
        WHEN configure() runs.
        THEN preserves existing settings on rerun.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            configure(path, 'default', 'Ubuntu-24.04')
            settings = json.loads(path.read_text())
            settings['settings']['APP_HOST_PORT'] = '28000'
            path.write_text(json.dumps(settings))
            before = path.read_bytes()
            configure(path, 'default', 'Ubuntu-24.04')
            self.assertEqual(path.read_bytes(), before)

    def test_rejects_retargeting_without_modifying_file(self):
        """
        GIVEN the setup config fixtures used by this case.
        WHEN configure() runs.
        THEN ValueError is raised and path.read_bytes() equals before.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            configure(path, 'default', 'Ubuntu-24.04')
            before = path.read_bytes()
            for context, distro in [('colima-rokorag', None), ('default', 'Other')]:
                with self.assertRaises(ValueError):
                    configure(path, context, distro)
                self.assertEqual(path.read_bytes(), before)

    def test_linux_settings_have_no_wsl_target(self):
        """
        GIVEN the setup config fixtures used by this case.
        WHEN configure() runs.
        THEN settings['docker_context'] equals 'colima-rokorag' and 'wsl_distribution'
          is absent from settings.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            configure(path, 'colima-rokorag')
            settings = json.loads(path.read_text())
            self.assertEqual(settings['docker_context'], 'colima-rokorag')
            self.assertNotIn('wsl_distribution', settings)
