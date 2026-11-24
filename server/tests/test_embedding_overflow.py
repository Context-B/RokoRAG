from io import BytesIO
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import pytest

from app.services.embedding_overflow import embed_with_overflow_recovery, is_input_too_long
from app.services.embedding_preparation import prepare_chunks
from shared.cloud_embedding_policy import cloud_preparation
from shared.embedding_chunk_target import reference_chunker
from shared.embedding_policy import EmbeddingInputTooLong


def rejection(message='texts[0] is too long. Max tokens per text must be at most 508', code=400):
    error = RuntimeError('Bifrost rejected the request: ' + message)
    error.__cause__ = HTTPError('https://fixture', code, 'Rejected', {}, BytesIO())
    return error


def counters():
    stats = Mock()
    stats.snapshot.return_value = {'epoch': 7}
    return stats


def test_isolates_bad_chunk_preserves_unicode_and_pairs_counts_once():
    """
    GIVEN the embedding overflow case configured with original and stats.
    WHEN embed_with_overflow_recovery() runs.
    THEN isolates bad chunk preserves unicode and pairs counts once.
    """
    original = ['short', 'résumé 日本語 😀 ' * 80, 'okay']
    stats = counters()

    def embed(texts):
        if any(len(text) > 70 for text in texts):
            raise rejection()
        return [[len(text)] for text in texts]

    result = embed_with_overflow_recovery(original, embed, stats=stats)
    assert ''.join(text for text, _ in result) == ''.join(original)
    assert all(vector == [len(text)] and len(text) <= 70 for text, vector in result)
    assert result[0] == ('short', [5])
    assert result[-1] == ('okay', [4])
    stats.record.assert_called_once_with(7, 3, 1)


@pytest.mark.parametrize('code,message', [
    (429, 'input too long'), (401, 'input too long'), (500, 'input too long'),
    (400, 'invalid API key'), (400, 'invalid dimensions'), (413, 'request entity too large')])
def test_unrelated_errors_are_not_split(code, message):
    """
    GIVEN embedding overflow with the supplied code, message cases.
    WHEN is_input_too_long() runs.
    THEN unrelated errors are not split.
    """
    error = rejection(message, code)
    assert not is_input_too_long(error)
    embed, stats = Mock(side_effect=error), counters()
    with pytest.raises(RuntimeError):
        embed_with_overflow_recovery(['hello'], embed, stats=stats)
    embed.assert_called_once()
    stats.record.assert_called_once_with(7, 1, 0)


def test_batch_only_limit_does_not_count_innocent_chunks():
    """
    GIVEN the embedding overflow case configured with stats.
    WHEN embed_with_overflow_recovery() runs.
    THEN batch only limit does not count innocent chunks.
    """
    stats = counters()
    def embed(texts):
        if len(texts) > 1:
            raise rejection()
        return [[1]]
    assert len(embed_with_overflow_recovery(['a', 'b'], embed, stats=stats)) == 2
    stats.record.assert_called_once_with(7, 2, 0)


def test_local_validation_rejection_recovers():
    """
    GIVEN the embedding overflow case configured with stats.
    WHEN all() runs.
    THEN all() is truthy and stats.record receives the expected call.
    """
    stats = counters()
    def embed(texts):
        if any(len(text) > 20 for text in texts):
            raise EmbeddingInputTooLong('Input exceeds limit')
        return [[1] for text in texts]
    result = embed_with_overflow_recovery(['a sentence. ' * 30], embed, stats=stats)
    assert all(len(text) <= 20 for text, _ in result)
    stats.record.assert_called_once_with(7, 1, 1)


def test_recovery_is_bounded_and_does_not_silently_drop_input():
    """
    GIVEN the embedding overflow case configured with stats.
    WHEN pytest.raises() runs.
    THEN recovery is bounded and does not silently drop input.
    """
    stats = counters()
    with pytest.raises(EmbeddingInputTooLong, match='remains too large'):
        embed_with_overflow_recovery(['x'], Mock(side_effect=rejection()), stats=stats)
    stats.record.assert_called_once_with(7, 1, 1)


@pytest.mark.parametrize('name', ['openai/text-embedding-3-small', 'cohere/embed-english-light-v3.0', 'provider/unknown'])
def test_document_target_400_and_native_limits(name):
    """
    GIVEN embedding overflow with the supplied name cases.
    WHEN prepare_chunks() runs.
    THEN document target 400 and native limits.
    """
    native = cloud_preparation(name)
    profile = {'route_type': 'cloud_bifrost', 'preparation': native.policy.public()}
    source = 'English sentence. 日本語 résumé 😀.\n\n' * 500
    chunks = list(prepare_chunks([source], profile, lambda: None, lambda fn: fn()))
    assert len(chunks) > 1
    assert all(reference_chunker().token_count(text) <= 400 for text in chunks)
    assert all(native.token_count(text) <= native.policy.max_tokens for text in chunks)


def test_stats_failure_does_not_abort_embedding():
    """
    GIVEN the embedding overflow case configured with stats.
    WHEN embed_with_overflow_recovery() runs.
    THEN stats failure does not abort embedding.
    """
    stats = counters()
    stats.snapshot.side_effect = RuntimeError('offline')
    assert embed_with_overflow_recovery(['hello'], lambda texts: [[1]], stats=stats) == [('hello', [1])]
    stats.record.assert_not_called()


def test_cancellation_during_recovery_is_respected():
    """
    GIVEN the embedding overflow fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN cancellation during recovery is respected.
    """
    stats, check = counters(), Mock(side_effect=[None, InterruptedError('cancelled')])
    with pytest.raises(InterruptedError):
        embed_with_overflow_recovery(['hello world'], Mock(side_effect=rejection()), check=check, stats=stats)


def test_reset_endpoint_and_percentage_render():
    """
    GIVEN the embedding overflow case configured with stats.
    WHEN reset_embedding_overflow_stats() runs.
    THEN stats.reset receives the expected call and b'0.00%' appears in response.body.
    """
    from console.main import reset_embedding_overflow_stats
    stats = counters()
    stats.snapshot.return_value = dict(epoch=8, attempted=0, oversized=0, percentage=0, reset_at='now')
    with patch('shared.embedding_overflow_stats.EmbeddingOverflowStats', return_value=stats):
        response = reset_embedding_overflow_stats(Mock())
    stats.reset.assert_called_once()
    assert b'0.00%' in response.body
    assert b'Reset counters' in response.body
