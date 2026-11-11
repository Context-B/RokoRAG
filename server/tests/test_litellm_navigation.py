# SPDX-License-Identifier: GPL-3.0-only
import unittest
from console.services.identity_bootstrap_service import IdentityBootstrapState
from console.services.litellm_navigation_service import open_litellm

class ModelNavigationTests(unittest.TestCase):
    def test_models_open_in_console(self):
        for mode in ('no_auth', 'local'):
            response = open_litellm(IdentityBootstrapState(status='complete', identity_mode=mode))
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers['location'], '/admin/ai?tab=models')
            self.assertNotIn('set-cookie', response.headers)

    def test_pending_setup_is_rejected(self):
        self.assertEqual(open_litellm(IdentityBootstrapState(status='pending')).status_code, 403)
