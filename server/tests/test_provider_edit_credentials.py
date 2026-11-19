from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.console_auth_fixtures import add_audit_context
import pytest

from console.model_sources import router, templates
from shared.model_sources import ModelSource


class Options(HTMLParser):
    def __init__(self):
        super().__init__()
        self.selected = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'option' and 'selected' in attrs:
            self.selected.append(attrs['value'])


def test_bedrock_editor_preserves_region_and_existing_key():
    """
    GIVEN the provider edit credentials case configured with source.
    WHEN render() runs.
    THEN bedrock editor preserves region and existing key.
    """
    source = ModelSource(str(uuid4()), 'bedrock', 'https://bedrock-runtime.eu-west-1.amazonaws.com',
                         credential_id=str(uuid4()))
    html = templates.env.get_template('admin/partials/provider_form.html').render(
        editing=source, sources=[source], credential_available=True)
    parser = Options()
    parser.feed(html)
    assert parser.selected == ['bedrock', source.credential_id]
    assert 'value="eu-west-1"' in html
    assert 'placeholder="••••••••"' in html
    assert 'Amazon Bedrock API key' in html


@pytest.mark.parametrize('changed_endpoint', [False, True])
def test_edit_preserves_credential_selection_after_validation_error(changed_endpoint):
    """
    GIVEN provider edit credentials with the supplied changed endpoint cases.
    WHEN render() runs.
    THEN edit preserves credential selection after validation error.
    """
    credential = uuid4()
    source = ModelSource(uuid4(), 'openai', 'https://api.cohere.ai/compatibility/v1', credential_id=credential)
    # Database UUIDs and submitted form strings must identify the same credential.
    draft = ModelSource(str(source.id), 'openai', source.endpoint + ('/changed' if changed_endpoint else ''),
                        credential_id=str(credential))
    html = templates.env.get_template('admin/partials/provider_form.html').render(editing=draft, sources=[source])
    parser = Options()
    parser.feed(html)
    assert parser.selected == ['openai', str(credential)]
    assert 'placeholder="••••••••"' not in html


@pytest.mark.parametrize('available', [True, False, None])
def test_edit_masks_only_native_confirmed_key(available):
    """
    GIVEN a provider credential whose endpoint status may be confirmed, absent, or
      unavailable.
    WHEN the administrator opens the source editor.
    THEN the mask appears only for a confirmed key and the other states are explained.
    """
    from shared.provider_credentials import ProviderCredentialError
    source = ModelSource(uuid4(), 'openai', 'https://api.cohere.ai/compatibility/v1', credential_id=uuid4())
    store, native = MagicMock(), MagicMock()
    store.source.return_value = source
    store.list_sources.return_value = [source]
    store.usage_counts.return_value = {}
    if available is None:
        native.call.side_effect = ProviderCredentialError('unavailable')
    else:
        native.call.return_value = SimpleNamespace(available=available)
    app = FastAPI()
    add_audit_context(app)
    app.include_router(router)
    with TestClient(app) as client, patch('console.model_sources.ModelSourceStore', return_value=store), \
            patch('console.model_sources.ProviderCredentialClient', return_value=native):
        response = client.get(f'/admin/ai/sources/{source.id}/edit')
    assert ('placeholder="••••••••"' in response.text) == (available is True)
    native.call.assert_called_once_with('Status', str(source.credential_id), source.endpoint)
    if available is False:
        assert 'No key is stored for this endpoint.' in response.text
    elif available is None:
        assert 'Unable to confirm' in response.text


def test_api_version_edit_with_blank_key_keeps_native_credential():
    """
    GIVEN a provider source with a key confirmed for its endpoint.
    WHEN the administrator clears the API version without supplying a replacement key.
    THEN the source keeps its existing credential ID and native storage receives no new
      key.
    """
    source = ModelSource(uuid4(), 'openai', 'https://api.cohere.ai/compatibility/v1',
                         api_version='v1', credential_id=uuid4())
    store, native = MagicMock(), MagicMock()
    store.list_sources.return_value = [source]
    store.usage_counts.return_value = {}
    native.call.return_value = SimpleNamespace(available=True)
    app = FastAPI()
    add_audit_context(app)
    app.include_router(router)
    with TestClient(app) as client, patch('console.model_sources.ModelSourceStore', return_value=store), \
            patch('console.model_sources.ProviderCredentialClient', return_value=native):
        response = client.post('/admin/ai/sources', data={
            'id': str(source.id), 'provider': 'openai', 'endpoint': source.endpoint,
            'api_version': '', 'credential_id': str(source.credential_id), 'api_key': ''})
    assert 'Source saved.' in response.text
    saved = store.save.call_args.args[0]
    assert saved.credential_id == str(source.credential_id)
    assert saved.api_version == ''
    native.store.assert_not_called()
    native.call.assert_called_once_with('Status', str(source.credential_id), source.endpoint)
