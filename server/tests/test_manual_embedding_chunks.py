import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from shared.cloud_embedding_policy import cloud_preparation
from shared.embedding_policy import EmbeddingPolicyError, EmbeddingInputTooLong
from console.services.embedding_profile_service import EmbeddingProfileService, CloudEmbeddingSelection


@pytest.mark.parametrize('size', [0, -1, 31, 32769, 100.5, True])
def test_unknown_model_requires_valid_explicit_character_limit(size):
    """
    GIVEN manual embedding chunks with the supplied size cases.
    WHEN pytest.raises() runs.
    THEN unknown model requires valid explicit character limit.
    """
    with pytest.raises(EmbeddingPolicyError, match='characters per chunk'):
        cloud_preparation('provider/new-embedding-model', size)


def test_manual_chunks_preserve_unicode_and_change_preparation_identity():
    """
    GIVEN the manual embedding chunks fixtures used by this case.
    WHEN cloud_preparation() runs.
    THEN 0 <= start <= covered is truthy and len() is at most 80.
    """
    model = cloud_preparation('provider/new-embedding-model', 80)
    text = ''.join(f'Paragraph {i} contains résumé 日本語 😀 and text.\n\n' for i in range(25))
    chunks = list(model.split(text))
    covered, previous = 0, 0
    for chunk in chunks:
        start = text.find(chunk, previous)
        assert 0 <= start <= covered
        covered, previous = start + len(chunk), start + 1
        assert len(chunk) <= 80
    assert covered == len(text)
    assert model.policy.public()['count_unit'] == 'characters'
    assert model.policy.preparation_id != cloud_preparation('provider/new-embedding-model', 81).policy.preparation_id
    assert model.inputs(['query'], query=True) == ['query']
    with pytest.raises(EmbeddingInputTooLong, match='character'):
        model.inputs(['x' * 81], query=True)


def test_known_model_keeps_verified_settings():
    """
    GIVEN the manual embedding chunks case configured with automatic.
    WHEN cloud_preparation() runs.
    THEN known model keeps verified settings.
    """
    automatic = cloud_preparation('cohere/embed-english-light-v3.0')
    assert automatic.policy == cloud_preparation('cohere/embed-english-light-v3.0', 1000).policy


def test_snapshot_chunking_uses_saved_fallback_without_network():
    """
    GIVEN the manual embedding chunks case configured with target.
    WHEN resolve_preparation() runs.
    THEN snapshot chunking uses saved fallback without network.
    """
    from app.services.embedding_preparation import resolve_preparation, prepare_chunks
    target = dict(route_type='cloud_bifrost', model_reference='id', vector_dimensions=384,
                  embedding_batch_size=64, chunk_chars=100)
    with patch('app.services.embedding_service.EmbeddingService') as service:
        service.return_value.bifrost_model_service.get_model.return_value.model_name = 'provider/unknown'
        profile = resolve_preparation(target)
    assert profile['chunk_chars'] == 100
    assert profile['preparation']['tokenizer'] == 'unicode-characters'
    chunks = list(prepare_chunks(['word ' * 100], profile, lambda: None, lambda call: call()))
    assert len(chunks) > 1
    assert all(len(chunk) <= 100 for chunk in chunks)


def test_selection_stages_manual_size_instead_of_changing_active_profile():
    """
    GIVEN the manual embedding chunks case configured with model.
    WHEN service.set_cloud_selection() runs.
    THEN selection.chunk_chars equals 1000 and stage.call_args.args[0]['chunk_chars']
      equals 1000.
    """
    model = SimpleNamespace(model_id='id', model_name='New model', provider='provider',
                            provider_model_name='unknown', bifrost_params={'model': 'provider/unknown'})
    service = EmbeddingProfileService('unused')
    with patch.object(service, '_stage_change', return_value=True) as stage:
        selection = service.set_cloud_selection(model, 384, 64, 1000)
    assert selection.chunk_chars == 1000
    assert stage.call_args.args[0]['chunk_chars'] == 1000


def test_apply_preserves_fallback_in_rebuild_confirmation():
    """
    GIVEN the manual embedding chunks case configured with request and model.
    WHEN asyncio.run() runs.
    THEN apply preserves fallback in rebuild confirmation.
    """
    from console.main import apply_embedding_config
    request = SimpleNamespace(form=AsyncMock(return_value={
        'route_type': 'cloud_bifrost', 'cloud_model_id': 'id',
        'cloud_vector_dimensions': '384', 'chunk_chars': '1000'}))
    model = SimpleNamespace(model_id='id', model_name='New model', provider='provider',
        provider_model_name='unknown', bifrost_params={'model': 'provider/unknown'},
        is_active=True, mode='embedding')
    profiles = Mock()
    profiles.get_active_route.return_value = 'cloud_bifrost'
    profiles.get_cloud_selection.return_value = CloudEmbeddingSelection('id', 'New model', 384, 64, 800)
    profiles.count_indexed_documents.return_value = 2
    with patch('console.main.model_service') as service, \
         patch('console.main.embedding_profile_service', return_value=profiles), \
         patch('console.main.embedding_config_response') as render:
        service.return_value.get_model.return_value = model
        asyncio.run(apply_embedding_config(request))
    assert render.call_args.kwargs['pending_change']['chunk_chars'] == 1000
    assert render.call_args.kwargs['selection'].chunk_chars == 1000
    profiles.set_cloud_selection.assert_not_called()


def test_editor_renders_manual_field_and_keeps_saved_value():
    """
    GIVEN the manual embedding chunks case configured with model and selection.
    WHEN render() runs.
    THEN editor renders manual field and keeps saved value.
    """
    from console.main import templates
    model = SimpleNamespace(model_id='id', model_name='New model', output_vector_size=384)
    selection = CloudEmbeddingSelection('id', 'New model', 384, 64, 1000)
    html = templates.env.get_template('admin/partials/embedding_config.html').render(
        models=[model], automatic_chunking={'id': False}, selection=selection, saved_selection=selection,
        local_selection=None, saved_local_selection=None, local_models=[], downloaded_local_models=[],
        displayed_route='cloud_bifrost', active_route='cloud_bifrost', vector_dimensions=384,
        embedding_batch_size=64, local_batch_default=8, cloud_batch_default=64)
    assert 'data-automatic-chunking="false"' in html
    assert 'name="chunk_chars"' in html
    assert 'Maximum characters per chunk' in html
    assert 'value="1000"' in html
