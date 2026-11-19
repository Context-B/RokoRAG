# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import os
import runpy
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch


class AcceleratorTests(unittest.TestCase):
    def setUp(self):
        with patch.dict(os.environ, DOCLING_DEVICE='cpu'), patch.dict(
                sys.modules, {'docling_serve.app': SimpleNamespace(create_app=lambda: None)}):
            self.verify = runpy.run_path('deployment/docling/bounded_app.py')['verify_accelerator']

    def test_cpu_does_not_query_driver(self):
        """
        GIVEN the Docling accelerator fixtures used by this case.
        WHEN self.verify() runs.
        THEN CPU does not query driver.
        """
        with patch.dict(os.environ, DOCLING_DEVICE='cpu'), patch('subprocess.check_output') as query:
            self.verify()
            query.assert_not_called()

    def check(self, supported, runtime='13.0'):
        def version(pointer):
            pointer._obj.value = supported
            return 0
        torch = Mock()
        torch.version.cuda = runtime
        torch.cuda.is_available.return_value = True
        torch.ones.return_value = MagicMock()
        value = torch.ones.return_value
        (value @ value).sum.return_value.item.return_value = 8
        with patch.dict(os.environ, DOCLING_DEVICE='cuda:0'), patch.dict(sys.modules, torch=torch), \
                patch('subprocess.check_output', return_value='616.92\n'), \
                patch('ctypes.CDLL', return_value=SimpleNamespace(cuDriverGetVersion=version)):
            self.verify()
        torch.ones.assert_called_once()

    def test_old_driver_names_installed_version_and_image_requirement(self):
        """
        GIVEN the Docling accelerator fixtures used by this case.
        WHEN self.check() runs.
        THEN the assertions verify old driver names installed version and image
          requirement.
        """
        with self.assertRaisesRegex(RuntimeError, '616.92 is too old.*image CUDA 13.0'):
            self.check(12070)

    def test_minor_compatibility_still_executes_kernel(self):
        """
        GIVEN the Docling accelerator fixtures used by this case.
        WHEN self.check() runs.
        THEN the assertions verify minor compatibility still executes kernel.
        """
        self.check(13000, '13.4')

    def test_newer_driver_executes_kernel(self):
        """
        GIVEN the Docling accelerator fixtures used by this case.
        WHEN self.check() runs.
        THEN the assertions verify newer driver executes kernel.
        """
        self.check(13040)
