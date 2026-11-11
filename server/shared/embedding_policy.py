# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Versioned embedding preparation; no inference or network access in this module."""
from dataclasses import asdict, dataclass
import hashlib
import json
import re


class EmbeddingPolicyError(ValueError):
    pass


class EmbeddingInputTooLong(EmbeddingPolicyError):
    pass


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


@dataclass(frozen=True)
class EmbeddingPolicy:
    model: str
    revision: str
    tokenizer: str
    max_tokens: int
    query_prefix: str
    document_prefix: str
    provenance: tuple[str, ...]
    backend: str

    @property
    def preparation_id(self):
        # A query prompt correction does not make document generations stale.
        return fingerprint([self.model, self.revision, self.tokenizer, self.max_tokens,
                            self.document_prefix, self.backend, 'boundary-split-v1-overlap10'])

    @property
    def document_format(self):
        # Preserve legacy unprefixed vectors, including Arctic. Unknown legacy
        # vectors still have no embedding_space and are never admitted by search.
        return fingerprint(self.document_prefix) if self.document_prefix else ''

    def public(self):
        return {**asdict(self), 'preparation_id': self.preparation_id,
                'document_format': self.document_format,
                'count_unit': 'characters' if self.tokenizer == 'unicode-characters' else 'tokens'}


class PreparedModel:
    def __init__(self, policy, tokenizer):
        self.policy, self.tokenizer = policy, tokenizer

    def token_count(self, text, *, query=False):
        prefix = self.policy.query_prefix if query else self.policy.document_prefix
        return self.tokenizer.count(prefix + text)

    def inputs(self, texts, *, query=False):
        prefix = self.policy.query_prefix if query else self.policy.document_prefix
        result = []
        for text in texts:
            if self.token_count(text, query=query) > self.policy.max_tokens:
                action = 'Shorten the search query.' if query else 'Prepare document chunks before embedding.'
                raise EmbeddingInputTooLong(f'Input exceeds {self.policy.max_tokens} tokens. {action}')
            result.append(prefix + text)
        return result

    def split(self, text):
        """Return source slices, never decoded/normalized tokenizer text."""
        if not text:
            return
        start = 0
        while start < len(text):
            # Bound tokenizer working memory even for a very large parser output.
            segment = text[start:start + 32768]
            ends = sorted({end for _, end in self.tokenizer.offsets(segment) if end > 0} | {len(segment)})
            low, high, fit = 0, len(ends) - 1, 0
            while low <= high:
                mid = (low + high) // 2
                if self.token_count(segment[:ends[mid]]) <= self.policy.max_tokens:
                    fit = ends[mid]
                    low = mid + 1
                else:
                    high = mid - 1
            if not fit:
                # A single tokenizer offset can cover an enormous unknown word.
                low, high = 1, len(segment)
                while low <= high:
                    mid = (low + high) // 2
                    if self.token_count(segment[:mid]) <= self.policy.max_tokens:
                        fit = mid
                        low = mid + 1
                    else:
                        high = mid - 1
            if not fit:
                raise EmbeddingPolicyError('The document instruction leaves no room for source text.')
            end = start + fit
            if end < len(text):
                boundaries = list(re.finditer(r'\n\s*\n|[.!?](?:[ \t]+|\n)', text[start:end]))
                # Do not create tiny chunks just to reach a distant boundary.
                candidates = [m.end() for m in boundaries if m.end() >= fit // 2]
                if candidates:
                    end = start + candidates[-1]
            chunk = text[start:end]
            self.inputs([chunk])  # Recheck after boundary adjustment.
            yield chunk
            if end == len(text):
                break
            offsets = self.tokenizer.offsets(chunk)
            overlap = max(1, len(offsets) // 10)
            next_start = start + offsets[-overlap][0] if offsets else end
            start = next_start if start < next_start < end else end


def effective_limit(*values):
    limits = [int(v) for v in values if isinstance(v, int) and not isinstance(v, bool) and 1 < v < 1_000_000]
    if not limits:
        raise EmbeddingPolicyError('Model token limit is unresolved; activation is unavailable.')
    return min(limits)
