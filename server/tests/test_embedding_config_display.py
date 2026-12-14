"""Exercise the Console's pipeline embedding form with isolated provider selections.

render_config builds the form through its normal response handler. These tests
inspect rendered HTML without contacting providers or writing database state.
"""
import re
from unittest.mock import Mock, patch

import pytest

from console.main import embedding_config, embedding_config_response, templates
from console.services.embedding_profile_service import CloudEmbeddingSelection
from console.services.bifrost_model_service import BifrostModel


def render_config(models, saved_selection=None, job=None, *, via_page=False, **edits):
    """Return the form context and HTML for provider models, optional saved choices and rebuild state."""
    profiles = Mock()
    profiles.get_cloud_selection.return_value = saved_selection
    profiles.get_local_selection.return_value = None
    profiles.get_active_route.return_value = 'cloud_bifrost'
    with (
        patch('console.main.index_lifecycle_context', return_value={}),
        patch('console.main.embedding_models', return_value=models),
        patch('console.main.embedding_profile_service', return_value=profiles),
        patch('console.main.fastembed_model_service') as local,
        patch('console.main.EmbeddingRebuildService') as rebuild,
        patch('console.main.templates.TemplateResponse') as response,
    ):
        local.return_value.list_models.return_value = []
        local.return_value.runtime_device.return_value = 'cpu'
        rebuild.return_value.latest.return_value = job
        if via_page:
            embedding_config(Mock())
        else:
            embedding_config_response(Mock(), **edits)
    context = response.call_args.kwargs['context']
    return context, templates.env.get_template('admin/partials/embedding_config.html').render(**context)


@pytest.mark.parametrize('budget,kind', [(512, "WARNING"), (2048, "GUIDANCE"), (3072, "GUIDANCE")])
def test_embedding_budget_keeps_provider_choices(monkeypatch, budget, kind):
    """GIVEN Setup sizing advice WHEN Pipeline opens THEN only low budgets show a warning and both routes remain available."""
    message = f"Your embedding budget is {budget:,} MiB. We recommend 2,048 MiB or more for local embedding in production."
    monkeypatch.setenv(f"ROKORAG_EMBEDDING_MEMORY_{kind}", message)
    _, html = render_config([])
    assert message in html
    assert ('<span aria-hidden="true">⚠</span>' in html) == (kind == "WARNING")
    for route in ("local_fastembed", "cloud_bifrost"):
        assert "disabled" not in re.search(fr'<option value="{route}"[^>]*>', html).group()


@pytest.mark.parametrize('reported_dimensions', [None, 1536, 384])
def test_cohere_defaults_to_verified_dimensions(reported_dimensions):
    """
    GIVEN embedding config display with the supplied reported dimensions cases.
    WHEN render_config() runs.
    THEN cohere defaults to verified dimensions.
    """
    model = BifrostModel('cohere-id', 'Cohere', 'cohere', 'embed-english-light-v3.0',
                         output_vector_size=reported_dimensions)
    context, html = render_config([model])
    assert context['vector_dimensions'] == 384
    assert 'data-dimensions="384"' in html
    assert 'Cohere - 384 dimensions' in html
    assert 'data-token-limit="508"' in html


def test_unknown_dimensions_are_blank_instead_of_openai_default():
    """
    GIVEN the embedding config display case configured with model.
    WHEN render_config() runs.
    THEN unknown dimensions are blank instead of openai default.
    """
    model = BifrostModel('unknown-id', 'Unknown', 'cohere', 'unknown')
    context, html = render_config([model])
    assert context['vector_dimensions'] == ''
    assert 'data-dimensions=""' in html
    assert 'input limit could not be verified' in html


@pytest.mark.parametrize('status', ['queued', 'running', 'failed'])
@pytest.mark.parametrize('via_page', [False, True])
def test_pending_cohere_rebuild_distinguished_from_active_openai(status, via_page):
    """
    GIVEN embedding config display with the supplied status, via page cases.
    WHEN render_config() runs.
    THEN context['selection'].model_id equals 'cohere-id' and
      context['saved_selection'].model_id equals 'openai-id'.
    """
    models = [BifrostModel('openai-id', 'OpenAI', 'openai', 'text-embedding-3-small', output_vector_size=1536),
              BifrostModel('cohere-id', 'Cohere', 'cohere', 'embed-english-light-v3.0')]
    selection = CloudEmbeddingSelection('openai-id', 'OpenAI', 1536)
    job = dict(id='job', status=status, completed_count=7, total_count=10, error=None,
               target_profile=dict(route_type='cloud_bifrost', model_reference='cohere-id', vector_dimensions=384))
    context, html = render_config(models, selection, job, via_page=via_page)
    assert context['selection'].model_id == 'cohere-id'
    assert context['saved_selection'].model_id == 'openai-id'
    assert context['vector_dimensions'] == 384
    assert 'selected>Cohere - 384 dimensions' in html
    assert 'data-saved-cloud-model="cohere-id"' in html
    assert 'data-saved-cloud-dimensions="384"' in html
    assert 'Active search model:' not in html
    assert 'Search continues on the current model' not in html
    assert 'Chosen model:</strong> cohere/embed-english-light-v3.0 - 384 dimensions' in html
    assert 'Searches continue using the prior model until the switch' in html
    assert ('Retry outstanding documents now' in html) == (status == 'failed')
    if status == 'failed':
        assert 'hx-post="/admin/ai/embedding/rebuild/job/resume"' in html
        assert 'Completed work is retained' in html
    assert ('every 5s' in html) == (status != 'failed')


def test_source_wait_shows_removal_count_and_blocks_partial_switch():
    """
    GIVEN the embedding config display case configured with job.
    WHEN render_config() runs.
    THEN source wait shows removal count and blocks partial switch.
    """
    job = dict(id='job',status='review',completed_count=99,total_count=105,
               deleted_count=5,waiting_count=1,failed_count=0,pending_count=0,error=None,
               target_profile=dict(route_type='cloud_bifrost',model_reference='model',vector_dimensions=384))
    _, html = render_config([],job=job)
    assert 'Deleted files removed:</strong> 5' in html
    assert '99 ready / 105 documents' in html
    assert 'Source files could not be verified' in html
    assert 'Retry outstanding documents now' in html
    assert 'Use chosen model with reduced coverage' not in html


def test_cancelled_rebuild_returns_to_active_selection():
    """
    GIVEN the embedding config display case configured with model.
    WHEN render_config() runs.
    THEN cancelled rebuild returns to active selection.
    """
    model = BifrostModel('openai-id', 'OpenAI', 'openai', 'text-embedding-3-small', output_vector_size=1536)
    context, _ = render_config([model], CloudEmbeddingSelection('openai-id', 'OpenAI', 1536),
                               dict(status='cancelled'))
    assert context['selection'].model_id == 'openai-id'
    assert not context['has_pending_rebuild']


def test_submitted_edit_takes_precedence_over_pending_rebuild():
    """
    GIVEN the embedding config display case configured with model and job.
    WHEN render_config() runs.
    THEN context['embedding_batch_size'] equals 16 and
      context['chosen_selection'].embedding_batch_size equals 32.
    """
    model = BifrostModel('cohere-id', 'Cohere', 'cohere', 'embed-english-light-v3.0')
    job = dict(id='job', status='failed', completed_count=7, total_count=10, error=None,
               target_profile=dict(route_type='cloud_bifrost', model_reference='cohere-id',
                                   vector_dimensions=384, embedding_batch_size=32))
    edit = CloudEmbeddingSelection('cohere-id', 'Cohere', 384, 16)
    context, _ = render_config([model], job=job, selection=edit)
    assert context['embedding_batch_size'] == 16
    assert context['chosen_selection'].embedding_batch_size == 32


def test_completed_rebuild_displays_saved_cohere_as_active():
    """
    GIVEN the embedding config display case configured with model and selection.
    WHEN render_config() runs.
    THEN context['selection'].model_id equals 'cohere-id' and 'Rebuild target:' is
      absent from html.
    """
    model = BifrostModel('cohere-id', 'Cohere', 'cohere', 'embed-english-light-v3.0')
    selection = CloudEmbeddingSelection('cohere-id', 'Cohere', 384)
    context, html = render_config([model], selection, dict(status='completed'))
    assert context['selection'].model_id == 'cohere-id'
    assert 'Rebuild target:' not in html
    assert 'Search with this model is not ready.' not in html
    assert 'selected>Cohere - 384 dimensions' in html


@pytest.mark.parametrize('activated', [None, False, True])
def test_completed_operation_has_no_pending_controls(activated):
    """
    GIVEN embedding config display with the supplied activated cases.
    WHEN render_config() runs.
    THEN completed operation has no pending controls.
    """
    model = BifrostModel('cohere-id', 'Cohere', 'cohere', 'embed-english-light-v3.0')
    job = dict(id='job', status='completed', completed_count=10, total_count=10,
               target_profile=dict(route_type='cloud_bifrost', model_reference='cohere-id', vector_dimensions=384))
    if activated is not None:
        job['activated'] = activated
    context, html = render_config([model], CloudEmbeddingSelection('cohere-id', 'Cohere', 384), job)
    assert not context['has_pending_rebuild']
    assert 'Re-index completed:' in html
    assert 'Searches now use the chosen model.' in html
    assert 'Updating documents for the chosen model.' not in html
    assert 'name="replace_pending"' not in html
    assert 'Cancel operation' not in html
    assert 'data-pending-rebuild="false"' in html
    assert 'data-rebuild-state=""' in html
    assert 'awaiting rebuild completion' not in html


@pytest.mark.parametrize('status,wording', [
    ('running', 'currently underway'), ('queued', 'queued'),
    ('paused', 'paused'), ('failed', 'paused'), ('review', 'awaiting review'),
])
def test_replacement_prompt_describes_actual_operation_state(status, wording):
    """
    GIVEN embedding config display with the supplied status, wording cases.
    WHEN render_config() runs.
    THEN the expected value appears in html and f'data-rebuild-state="{wording}"'
      appears in html.
    """
    model = BifrostModel('cohere-id', 'Cohere', 'cohere', 'embed-english-light-v3.0')
    job = dict(id='job', status=status, completed_count=7, total_count=10,
               target_profile=dict(route_type='cloud_bifrost', model_reference='cohere-id', vector_dimensions=384))
    _, html = render_config([model], job=job)
    assert f'A re-index is {wording}. Stop it and restart with this model and chunk settings when I click Apply.' in html
    assert f'data-rebuild-state="{wording}"' in html
