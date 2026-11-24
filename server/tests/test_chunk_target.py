import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from shared.embedding_chunk_target import reference_chunker, validate_chunk_target, CHUNKING_REVISION
from shared.embedding_policy import fingerprint
from shared.embedding_space import embedding_space
from shared.cloud_embedding_policy import cloud_preparation
from app.services.embedding_preparation import prepare_chunks, resolve_preparation
from console.services.embedding_profile_service import CloudEmbeddingSelection, LocalEmbeddingSelection, EmbeddingProfileService
from console.services.bifrost_model_service import BifrostModel
from shared.audit_context import AuditContext
from tests.console_auth_fixtures import administrator_principal, confirmed_native_audit
from tests.test_embedding_config_display import render_config


@pytest.mark.parametrize('value', [None, True, 31, 8193, 2.5, '400'])
def test_invalid_target(value):
    """
    GIVEN chunk target with the supplied value cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    with pytest.raises(ValueError, match='32 and 8192'):
        validate_chunk_target(value)


@pytest.mark.parametrize('target', [32, 200, 400, 800, 8192])
@pytest.mark.parametrize('model', ['openai/text-embedding-3-small', 'cohere/embed-english-light-v3.0', 'provider/unknown'])
def test_target_controls_preparation_and_native_limits(target, model):
    """
    GIVEN chunk target with the supplied target, model cases.
    WHEN all() runs.
    THEN target controls preparation and native limits.
    """
    native = cloud_preparation(model, chunk_target_tokens=target)
    profile = dict(route_type='cloud_bifrost', chunk_target_tokens=target, preparation=native.policy.public())
    chunks = list(prepare_chunks(['hello ' * 1800], profile, lambda: None, lambda fn: fn()))
    assert all(reference_chunker().token_count(text) <= target for text in chunks)
    assert all(native.token_count(text) <= native.policy.max_tokens for text in chunks)
    if target > 400:
        assert any(reference_chunker().token_count(text) > 400 for text in chunks)


def test_local_target_precedes_native_preparation():
    """
    GIVEN the chunk target case configured with profile.
    WHEN all() runs.
    THEN all() is truthy and len() is greater than 1.
    """
    profile = dict(route_type='local_fastembed', model_reference='local', chunk_target_tokens=200,
                   preparation={'preparation_id': 'native'})
    def local(path, body):
        assert all(reference_chunker().token_count(t) <= 200 for t in body['texts'])
        return {'preparation_id': 'native', 'chunks': [{'text': t} for t in body['texts']]}
    with patch('app.services.embedding_preparation.local_request', side_effect=local):
        chunks = list(prepare_chunks(['word ' * 1200], profile, lambda: None, lambda fn: fn()))
    assert len(chunks) > 1


def test_default_snapshot_identity_is_unchanged_and_target_is_frozen():
    """
    GIVEN the chunk target case configured with base.
    WHEN resolve_preparation() runs.
    THEN default snapshot identity is unchanged and target is frozen.
    """
    base = dict(route_type='cloud_bifrost', model_reference='id', vector_dimensions=1536, embedding_batch_size=64)
    with patch('app.services.embedding_service.EmbeddingService') as service:
        service.return_value.bifrost_model_service.get_model.return_value.model_name = 'openai/text-embedding-3-small'
        old = resolve_preparation(base)
        explicit = resolve_preparation({**base, 'chunk_target_tokens': 400})
        changed = resolve_preparation({**base, 'chunk_target_tokens': 800})
    assert old == explicit
    assert old['generation_preparation_id'] == fingerprint([old['preparation']['preparation_id'], embedding_space(old), CHUNKING_REVISION])
    assert changed['generation_preparation_id'] != old['generation_preparation_id']
    assert changed['chunk_target_tokens'] == 800
    assert embedding_space(changed) == embedding_space(old)


@pytest.mark.parametrize('route', ['cloud_bifrost', 'local_fastembed'])
def test_target_change_requires_confirmation_and_preserves_form(route):
    """
    GIVEN an indexed corpus and a submitted cloud or local chunk target.
    WHEN an administrator submits the change and then confirms it.
    THEN the form retains the target and the selection is written only after
      confirmation.
    """
    from console.main import apply_embedding_config
    model = BifrostModel('id', 'OpenAI', 'openai', 'text-embedding-3-small', mode='embedding')
    profiles = Mock()
    profiles.get_active_route.return_value = route
    profiles.get_cloud_selection.return_value = CloudEmbeddingSelection('id', 'OpenAI', 1536)
    profiles.get_local_selection.return_value = LocalEmbeddingSelection('local', 384)
    profiles.count_indexed_documents.return_value = 5
    request = SimpleNamespace(form=AsyncMock(return_value=dict(route_type=route, cloud_model_id='id',
        cloud_vector_dimensions='1536', local_model_name='local', chunk_target_tokens='0.8K',
        embedding_batch_size='64' if route == 'cloud_bifrost' else '8')))
    with patch('console.main.embedding_profile_service', return_value=profiles), \
         patch('console.main.model_service') as cloud, patch('console.main.fastembed_model_service') as local, \
         patch('console.main.embedding_config_response') as render:
        cloud.return_value.get_model.return_value = model
        local.return_value.get_model.return_value = SimpleNamespace(model_name='local', dimensions=384, downloaded=True)
        asyncio.run(apply_embedding_config(request))
    assert render.call_args.kwargs['pending_change']['chunk_target_tokens'] == 800
    key = 'selection' if route == 'cloud_bifrost' else 'local_selection'
    assert render.call_args.kwargs[key].chunk_target_tokens == 800
    profiles.set_cloud_selection.assert_not_called()
    profiles.set_local_selection.assert_not_called()

    request.state = SimpleNamespace(audit_context=AuditContext.from_principal(administrator_principal()))
    request.form.return_value['confirm_change'] = 'yes'
    with patch('console.main.embedding_profile_service', return_value=profiles), \
         patch('console.main.model_service') as cloud, patch('console.main.fastembed_model_service') as local, \
         confirmed_native_audit(), patch('console.main.pending_embedding_rebuild', return_value=True), \
         patch('console.main.embedding_config_response'):
        cloud.return_value.get_model.return_value = model
        local.return_value.get_model.return_value = SimpleNamespace(model_name='local', dimensions=384, downloaded=True)
        asyncio.run(apply_embedding_config(request))
    if route == 'cloud_bifrost':
        profiles.set_cloud_selection.assert_called_once_with(model, 1536, 64, None, 800)
    else:
        profiles.set_local_selection.assert_called_once_with('local', 384, 8, 800)


@pytest.mark.parametrize('route', ['cloud_bifrost', 'local_fastembed'])
def test_invalid_form_target_does_not_write(route):
    """
    GIVEN chunk target with the supplied route cases.
    WHEN asyncio.run() runs.
    THEN invalid form target does not write.
    """
    from console.main import apply_embedding_config
    request = SimpleNamespace(form=AsyncMock(return_value=dict(route_type=route, chunk_target_tokens='8193')))
    with patch('console.main.embedding_profile_service') as profiles, patch('console.main.embedding_config_response') as render:
        asyncio.run(apply_embedding_config(request))
    assert '32 and 8192' in render.call_args.kwargs['error']
    profiles.assert_not_called()
    key = 'selection' if route == 'cloud_bifrost' else 'local_selection'
    assert render.call_args.kwargs[key].chunk_target_tokens == 8193


def test_page_reload_and_pending_rebuild_show_chosen_target():
    """
    GIVEN the chunk target case configured with model and saved.
    WHEN render_config() runs.
    THEN context['chunk_target_tokens'] equals 200 and 'name="chunk_target_tokens"'
      appears in html.
    """
    model = BifrostModel('id', 'Cohere', 'cohere', 'embed-english-light-v3.0')
    saved = CloudEmbeddingSelection('id', 'Cohere', 384, chunk_target_tokens=200)
    context, html = render_config([model], saved, via_page=True)
    assert context['chunk_target_tokens'] == 200
    assert 'name="chunk_target_tokens"' in html
    job = dict(id='job', status='failed', completed_count=1, total_count=2, error='failed',
               target_profile=dict(route_type='cloud_bifrost', model_reference='id', vector_dimensions=384, chunk_target_tokens=800))
    context, html = render_config([model], saved, job, via_page=True)
    assert context['chunk_target_tokens'] == 800
    assert 'data-saved-cloud-chunk-target="800"' in html


def test_unknown_cloud_embedding_validation_has_no_hidden_400_cap():
    """
    GIVEN the chunk target case configured with client.
    WHEN service.embed_cloud_batch() runs.
    THEN unknown cloud embedding validation has no hidden 400 cap.
    """
    from app.services.embedding_service import EmbeddingService
    client = Mock()
    client.get_model.return_value = SimpleNamespace(model_name='provider/unknown', is_active=True, mode='embedding')
    client.embed_batch.return_value = [[1., 2.]]
    service = EmbeddingService(profile_service=Mock(), bifrost_model_service=client)
    assert service.embed_cloud_batch(['hello ' * 600], 'id', 2, chunk_target_tokens=800) == [[1., 2.]]
