"""A stable reference size, separate from each embedding model's hard limit."""
from functools import lru_cache

DEFAULT_CHUNK_TOKENS = 400
CHUNKING_REVISION = 'cl100k-400-overlap10-v1'


def validate_chunk_target(value):
    if type(value) is not int or not 32 <= value <= 8192:
        raise ValueError('Target chunk size must be a whole number between 32 and 8192 reference tokens.')
    return value


def chunking_revision(target=DEFAULT_CHUNK_TOKENS):
    validate_chunk_target(target)
    return f'cl100k-{target}-overlap10-v1'


@lru_cache(maxsize=32)
def reference_chunker(document_prefix='', chunk_target_tokens=DEFAULT_CHUNK_TOKENS):
    from shared.cloud_embedding_policy import OpenAITokenizer
    from shared.embedding_policy import EmbeddingPolicy, PreparedModel
    return PreparedModel(EmbeddingPolicy('reference', chunking_revision(chunk_target_tokens), 'cl100k_base',
        chunk_target_tokens, '', document_prefix, ('application chunk target',), 'reference'), OpenAITokenizer())


def split_rejected_text(text):
    """Bisect at a reference-token character offset without losing Unicode/text."""
    if len(text) < 2:
        raise ValueError('Cannot split an oversized single-character input.')
    offsets = reference_chunker().tokenizer.offsets(text)
    middle = offsets[len(offsets) // 2][0] if offsets else len(text) // 2
    if not 0 < middle < len(text):
        middle = len(text) // 2
    return [text[:middle], text[middle:]]
