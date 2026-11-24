import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from console.services.numeric_input import parse_count


@pytest.mark.parametrize('text, expected', [
    ('500', 500), ('8k', 8000), ('1.5K', 1500), (' 0.2k ', 200),
    ('0.032k', 32), ('8.192k', 8192), ('0.256k', 256),
    ('0.001k', 1), ('0000000400', 400), ('0.0001k', None),
    ('', None), ('1.5', None), ('1e3', None), ('-1', None),
    ('1 k', None), ('1kk', None), ('00000000400', None),
])
def test_count_syntax(text, expected):
    """
    GIVEN numeric input with the supplied text, expected cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and parse_count() equals expected.
    """
    if expected is None:
        with pytest.raises(ValueError):
            parse_count(text)
    else:
        assert parse_count(text) == expected


@pytest.mark.parametrize('route', ['cloud_bifrost', 'local_fastembed'])
@pytest.mark.parametrize('target,batch', [('8.193k', '64'), ('400', '1k'), ('400', '0.2k'), ('400', '0.064K'), ('oops', '64'), ('400', '')])
def test_invalid_counts_preserve_text_without_saving(route, target, batch):
    """
    GIVEN numeric input with the supplied route, target, batch cases.
    WHEN asyncio.run() runs.
    THEN invalid counts preserve text without saving.
    """
    from console.main import apply_embedding_config
    request = SimpleNamespace(form=AsyncMock(return_value=dict(
        route_type=route, chunk_target_tokens=target, embedding_batch_size=batch)))
    with patch('console.main.embedding_profile_service') as profiles, \
         patch('console.main.embedding_config_response') as render:
        asyncio.run(apply_embedding_config(request))
    profiles.assert_not_called()
    assert render.call_args.kwargs['error']
    assert render.call_args.kwargs['count_inputs'] == dict(
        chunk_target_tokens=target, embedding_batch_size=batch)


def test_batch_count_accepts_only_digits():
    """
    GIVEN the numeric input fixtures used by this case.
    WHEN parse_count() runs.
    THEN batch count accepts only digits.
    """
    assert parse_count(' 200 ', allow_k=False) == 200
    for value in ['0.2k', '1K', '2.0', '1e2']:
        with pytest.raises(ValueError, match='digits only'):
            parse_count(value, allow_k=False)
