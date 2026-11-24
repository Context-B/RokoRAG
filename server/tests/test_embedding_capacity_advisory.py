from unittest.mock import patch

import pytest

from console.main import local_embedding_limit
from console.services.fastembed_model_service import FastEmbedModelService, FastEmbedModelError
from console.services.bifrost_model_service import BifrostModel
from tests.test_embedding_config_display import render_config


def test_only_verified_cloud_limits_are_exposed():
    """
    GIVEN the embedding capacity advisory case configured with models.
    WHEN render_config() runs.
    THEN only verified cloud limits are exposed.
    """
    models = [BifrostModel('known', 'Cohere', 'cohere', 'embed-english-light-v3.0'),
              BifrostModel('unknown', 'Other', 'cohere', 'unknown')]
    context, html = render_config(models)
    assert context['model_token_limits'] == {'known': 508}
    assert 'data-token-limit="508"' in html
    assert 'data-token-limit=""' in html


@pytest.mark.parametrize('policy, expected', [({'max_tokens': 512}, 512),
    ({'max_tokens': 0}, None), ({'max_tokens': True}, None), ({}, None)])
def test_local_lookup_is_bounded_and_read_only(policy, expected):
    """
    GIVEN embedding capacity advisory with the supplied policy, expected cases.
    WHEN service.input_token_limit() runs.
    THEN local lookup is bounded and read only.
    """
    service = FastEmbedModelService('http://fastembed')
    with patch.object(service, '_request', return_value=policy) as request:
        assert service.input_token_limit('org/model') == expected
    request.assert_called_once_with('GET', '/preparation/org%2Fmodel', timeout_seconds=3)


def test_local_lookup_failure_returns_unknown():
    """
    GIVEN the embedding capacity advisory fixtures used by this case.
    WHEN local_embedding_limit() runs.
    THEN local lookup failure returns unknown.
    """
    with patch('console.main.fastembed_model_service') as factory:
        factory.return_value.input_token_limit.side_effect = FastEmbedModelError('Unavailable')
        assert local_embedding_limit('model') == {'max_tokens': None}
