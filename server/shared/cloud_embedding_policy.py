# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Explicit, offline preparation policies for supported cloud embedding models."""
from functools import lru_cache
from bisect import bisect_left, bisect_right
import hashlib
from pathlib import Path

from shared.embedding_policy import EmbeddingPolicy, EmbeddingPolicyError, EmbeddingInputTooLong, PreparedModel


class OpenAITokenizer:
    def __init__(self):
        import tiktoken
        self.encoding = tiktoken.get_encoding('cl100k_base')

    def count(self, text):
        return len(self.encoding.encode(text, disallowed_special=()))

    def offsets(self, text):
        positions, total = [0], 0
        for char in text:
            total += len(char.encode())
            positions.append(total)
        result, end = [], 0
        for token in self.encoding.encode(text, disallowed_special=()):
            start = end
            end += len(self.encoding.decode_single_token_bytes(token))
            result.append((max(0, bisect_right(positions, start) - 1), bisect_left(positions, end)))
        return result


COHERE_LIGHT_REVISION = 'af99964c9f9b5356e7c690bec577743df457fcb2'
COHERE_LIGHT_SHA256 = '243655762254d2a961c98b2b8b9d5783dfdb66ff0be4dee94207fb94b35938a0'


def fixed_embedding_dimensions(model_name):
    """Verified fixed output sizes; None leaves catalog/user sizes available."""
    return {'cohere/embed-english-light-v3.0': 384}.get(model_name)


class CohereLightTokenizer:
    def __init__(self):
        from tokenizers import Tokenizer
        path = Path(__file__).parent / 'tokenizers' / 'cohere-embed-english-light-v3.json'
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != COHERE_LIGHT_SHA256:
            raise EmbeddingPolicyError('Cohere tokenizer checksum mismatch. Reinstall the application image.')
        self.tokenizer = Tokenizer.from_str(data.decode('utf-8'))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()

    def count(self, text):
        # Cohere's live API enforces 508 text tokens for this model. Count
        # content directly; model/task special tokens are outside that budget.
        return len(self.tokenizer.encode(text, add_special_tokens=False).ids)

    def offsets(self, text):
        return self.tokenizer.encode(text, add_special_tokens=False).offsets


class CharacterTokenizer:
    def count(self, text):
        return len(text)

    def offsets(self, text):
        return [(i, i + 1) for i in range(len(text))]


class ManualPreparation(PreparedModel):
    def inputs(self, texts, *, query=False):
        if any(len(text) > self.policy.max_tokens for text in texts):
            raise EmbeddingInputTooLong('Input exceeds the configured character chunk size. '
                                       + ('Shorten the search query.' if query else 'Prepare document chunks before embedding.'))
        return list(texts)


class ReferencePreparation(PreparedModel):
    def inputs(self, texts, *, query=False):
        # This is a document sizing convention, not the unknown model's limit.
        return list(texts) if query else super().inputs(texts)


@lru_cache(maxsize=32)
def cloud_preparation(model_name, chunk_chars=None, chunk_target_tokens=400):
    from shared.embedding_chunk_target import validate_chunk_target
    validate_chunk_target(chunk_target_tokens)
    if model_name == 'cohere/embed-english-light-v3.0':
        policy = EmbeddingPolicy('cohere/embed-english-light-v3.0',
            COHERE_LIGHT_REVISION + ':content-limit-508-v2', COHERE_LIGHT_SHA256, 508, '', '',
            ('https://docs.cohere.com/docs/cohere-embed',
             'https://huggingface.co/CohereLabs/Cohere-embed-english-light-v3.0/tree/' + COHERE_LIGHT_REVISION),
            'cohere-api')
        return PreparedModel(policy, CohereLightTokenizer())
    # Do not infer a provider from an arbitrary deployment alias.
    name = model_name.removeprefix('openai/')
    if name not in {'text-embedding-3-large', 'text-embedding-3-small', 'text-embedding-ada-002'}:
        if chunk_chars is None:
            from shared.embedding_chunk_target import reference_chunker
            from dataclasses import replace
            reference = reference_chunker(chunk_target_tokens=chunk_target_tokens)
            return ReferencePreparation(replace(reference.policy, model=model_name,
                backend='unverified-cloud'), reference.tokenizer)
        if type(chunk_chars) is not int or not 32 <= chunk_chars <= 32768:
            raise EmbeddingPolicyError('An optional character limit must be 32–32768 characters per chunk.')
        return ManualPreparation(EmbeddingPolicy(model_name, 'manual-characters-v1',
            'unicode-characters', chunk_chars, '', '', ('administrator-supplied chunk size',),
            'manual-cloud'), CharacterTokenizer())
    policy = EmbeddingPolicy(name, 'openai-v1', 'cl100k_base', 8192, '', '',
        ('https://developers.openai.com/api/docs/guides/embeddings',), 'openai-api')
    return PreparedModel(policy, OpenAITokenizer())
