"""Recover document embeddings from explicit input-length rejections only."""
import logging
import re
from urllib.error import HTTPError

from shared.embedding_policy import EmbeddingInputTooLong
from shared.embedding_chunk_target import split_rejected_text
from shared.embedding_overflow_stats import EmbeddingOverflowStats

logger = logging.getLogger(__name__)


def is_input_too_long(error):
    seen, messages, status = set(), [], None
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, EmbeddingInputTooLong):
            return True
        messages.append(str(error))
        if isinstance(error, HTTPError):
            status = error.code
            if status == 400 and (error.headers or {}).get('X-ROKORAG-Embedding-Input') == 'too-long':
                return True
        error = error.__cause__ or error.__context__
    if status not in {400, 422}:
        return False
    message = ' '.join(messages).lower()
    return bool(re.search(
        r'context_length_exceeded|maximum context length|'
        r'max(?:imum)? tokens per text|'
        r'(?:input|text|sequence)(?:\[\d+\])? (?:is |are )?too long|'
        r'(?:input|text|sequence).{0,80}exceeds? .{0,40}(?:token|context|length) limit', message))


def embed_with_overflow_recovery(texts, embed, *, check=lambda: None, stats=None):
    """Return (text, vector) pairs: splitting must also change persisted text.

    Batch errors are isolated before counting a root chunk as oversized. Retry
    pieces count against that original chunk, never inflate the denominator.
    """
    oversized = set()
    epoch = None
    try:
        stats = stats if stats is not None else EmbeddingOverflowStats()
        epoch = stats.snapshot()['epoch']
    except Exception:
        logger.warning('Embedding overflow counters unavailable')
    calls = 0

    def run(items, depth=0):
        nonlocal calls
        check()
        calls += 1
        if calls > max(128, len(texts) * 128):
            raise EmbeddingInputTooLong('Input-size recovery limit reached; choose a smaller chunk size.')
        try:
            vectors = embed([text for _, text in items])
        except Exception as error:
            if not is_input_too_long(error):
                raise
            if len(items) > 1:
                middle = len(items) // 2
                return run(items[:middle], depth) + run(items[middle:], depth)
            root, text = items[0]
            if root not in oversized:
                logger.warning('Embedding chunk rejected as too large; splitting for retry')
            oversized.add(root)
            if depth >= 12 or len(text) < 2:
                raise EmbeddingInputTooLong('Input remains too large after splitting; check the model input limit.') from error
            parts = split_rejected_text(text)
            # Submit separately so only offending pieces are split further.
            return run([(root, parts[0])], depth + 1) + run([(root, parts[1])], depth + 1)
        if len(vectors) != len(items):
            raise RuntimeError('Embedding response count does not match submitted chunks.')
        return [(text, vector) for (_, text), vector in zip(items, vectors, strict=True)]

    try:
        return run(list(enumerate(texts))) if texts else []
    finally:
        if epoch is not None:
            try:
                stats.record(epoch, len(texts), len(oversized))
            except Exception:
                logger.warning('Unable to update embedding overflow counters')
