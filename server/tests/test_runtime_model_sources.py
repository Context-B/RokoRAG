# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Provider source validation; runtime coverage lives in test_bifrost_adapter.py."""
import unittest
from uuid import uuid4

from shared.model_sources import ModelSource, ModelSourceError, normalize_endpoint


class SourceValidationTests(unittest.TestCase):
    def test_bedrock_requires_a_public_regional_endpoint_and_key(self):
        """
        GIVEN the runtime model sources fixtures used by this case.
        WHEN validate() runs.
        THEN bedrock requires a public regional endpoint and key.
        """
        for endpoint in ('https://example.com', 'https://bedrock-runtime.us-east-1.amazonaws.com/other',
                         'http://bedrock-runtime.us-east-1.amazonaws.com',
                         'https://bedrock-runtime.us-east-1.amazonaws.com.evil.test'):
            with self.subTest(endpoint=endpoint), self.assertRaises(ModelSourceError):
                ModelSource(str(uuid4()), 'bedrock', endpoint, credential_id=str(uuid4())).validate()
        with self.assertRaises(ModelSourceError):
            ModelSource(str(uuid4()), 'bedrock', 'https://bedrock-runtime.us-east-1.amazonaws.com').validate()

    def test_named_provider_catalog_validation(self):
        """
        GIVEN the runtime model sources fixtures used by this case.
        WHEN source.validate() runs.
        THEN len() equals 35 and ModelSourceError is raised.
        """
        from shared.model_providers import PROVIDERS
        self.assertEqual(len(PROVIDERS), 35)  # 34 upstream providers plus compatibility mode
        for name, definition in PROVIDERS.items():
            with self.subTest(provider=name):
                source = ModelSource(str(uuid4()), name, definition.endpoint or 'http://server:8000',
                    credential_id=None if definition.key_optional else str(uuid4()),
                    local_name='test' if name == 'local' else None)
                if definition.unavailable:
                    with self.assertRaises(ModelSourceError):
                        source.validate()
                else:
                    source.validate()

    def test_endpoint_rejects_embedded_credentials_and_ambiguous_destinations(self):
        """
        GIVEN the runtime model sources fixtures used by this case.
        WHEN normalize_endpoint() runs.
        THEN endpoint rejects embedded credentials and ambiguous destinations.
        """
        for value in ['https://key@example.com', 'https://a/?key=x', 'file:///tmp/key', 'https://a/#x', 'https://a/ x']:
            with self.subTest(value=value), self.assertRaises(ModelSourceError):
                normalize_endpoint(value)

    def test_local_can_omit_credential_but_hosted_cannot(self):
        """
        GIVEN the runtime model sources fixtures used by this case.
        WHEN validate() runs.
        THEN local can omit credential but hosted cannot.
        """
        ModelSource(str(uuid4()), 'local', 'http://llm:8000/v1', local_name='Local test server').validate()
        with self.assertRaises(ModelSourceError):
            ModelSource(str(uuid4()), 'openai', 'https://api.openai.com/v1').validate()
