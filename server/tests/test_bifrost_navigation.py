"""Verify the Console gateway links and configuration compatibility."""
# SPDX-License-Identifier: GPL-3.0-only
import unittest
from console.services.identity_bootstrap_service import IdentityBootstrapState
from console.services.bifrost_navigation_service import open_bifrost
from shared.public_urls import from_environment

class ModelNavigationTests(unittest.TestCase):
    def test_saved_gateway_url_accepts_legacy_name(self):
        """GIVEN a legacy gateway origin and a new canonical origin.
        WHEN Console resolves its gateway address.
        THEN the legacy origin works and an explicit canonical origin wins.
        """
        saved = {'LITELLM_PUBLIC_URL': 'http://localhost:11400/'}
        self.assertEqual(from_environment('BIFROST_PUBLIC_URL', saved), 'http://localhost:11400')
        saved['BIFROST_PUBLIC_URL'] = 'https://models.example/'
        self.assertEqual(from_environment('BIFROST_PUBLIC_URL', saved), 'https://models.example')

    def test_old_console_link_redirects_to_bifrost(self):
        """GIVEN a bookmarked legacy gateway link.
        WHEN it reaches the Console route.
        THEN the response redirects to the canonical gateway link.
        """
        from console.main import legacy_model_gateway_link
        response = legacy_model_gateway_link()
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['location'], '/services/bifrost')

    def test_models_open_in_console(self):
        """
        GIVEN the BiFrost navigation fixtures used by this case.
        WHEN open_bifrost() runs.
        THEN response.status_code equals 303 and response.headers['location'] equals
          '/admin/ai?tab=models'.
        """
        for mode in ('no_auth', 'local'):
            response = open_bifrost(IdentityBootstrapState(status='complete', identity_mode=mode))
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers['location'], '/admin/ai?tab=models')
            self.assertNotIn('set-cookie', response.headers)

    def test_pending_setup_is_rejected(self):
        """
        GIVEN the BiFrost navigation fixtures used by this case.
        WHEN open_bifrost() runs.
        THEN pending setup is rejected.
        """
        self.assertEqual(open_bifrost(IdentityBootstrapState(status='pending')).status_code, 403)
