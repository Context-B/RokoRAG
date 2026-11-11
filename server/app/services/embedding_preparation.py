# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Resolve one preparation snapshot for a search or file generation."""
import json
from urllib.parse import quote
from urllib.request import Request, urlopen

from app.core.config import settings
from shared.cloud_embedding_policy import cloud_preparation
from shared.embedding_policy import EmbeddingPolicyError, fingerprint
from shared.embedding_space import embedding_space
from shared.embedding_chunk_target import reference_chunker, chunking_revision


def local_request(path, body=None):
    request = Request(settings.fastembed_url.rstrip('/') + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={'Content-Type': 'application/json'})
    with urlopen(request, timeout=60) as response:
        return json.load(response)


def resolve_preparation(profile):
    target = profile.get('chunk_target_tokens', 400)
    revision = chunking_revision(target)
    if profile['route_type'] == 'local_fastembed':
        policy = local_request('/preparation/' + quote(profile['model_reference'], safe=''))
    else:
        from app.services.embedding_service import EmbeddingService
        model = EmbeddingService().litellm_model_service.get_model(profile['model_reference'])
        policy = cloud_preparation(model.model_name, profile.get('chunk_chars'), target).policy.public()
    resolved = {**profile, 'chunk_target_tokens': target, 'preparation': policy, 'document_format': policy['document_format']}
    if profile['route_type'] == 'cloud_litellm':
        # A Bifrost deployment ID can be edited to route to a different model.
        # The deployment UUID alone is not an embedding-space identity.
        resolved['provider_model'] = policy['model']
    resolved['document_chunking'] = revision
    resolved['generation_preparation_id'] = fingerprint([policy['preparation_id'], embedding_space(resolved), revision])
    return resolved


def prepare_chunks(chunks, profile, check, retry):
    # The reference target is independent of model-specific tokenizer limits.
    # Native preparation still runs afterwards to enforce the model's budget.
    chunker = reference_chunker(profile['preparation'].get('document_prefix', ''), profile.get('chunk_target_tokens', 400))
    chunks = (part for text in chunks for part in chunker.split(text.replace('\x00', ' ').strip()))
    policy = profile['preparation']
    for text in chunks:
        check()
        if not text:
            continue
        if profile['route_type'] == 'local_fastembed':
            # Bound transport independently of parser behavior, preserving all text.
            start = 0
            while start < len(text):
                segment = text[start:start + 32768]
                body = {'model_name': profile['model_reference'], 'texts': [segment],
                        'preparation_id': policy['preparation_id']}
                result = retry(lambda: local_request('/prepare-documents', body))
                if result['preparation_id'] != policy['preparation_id']:
                    raise EmbeddingPolicyError('Model preparation changed during indexing.')
                parts = result['chunks']
                if start + len(segment) < len(text) and len(parts) > 1:
                    # Carry the last piece into the next transport window, so
                    # splitting retains overlap even at transport boundaries.
                    carry = parts[-1]['text']
                    parts = parts[:-1]
                    consumed = len(segment) - len(carry)
                else:
                    consumed = len(segment)
                for chunk in parts:
                    check()
                    yield chunk['text']
                start += consumed
        else:
            prepared = cloud_preparation(policy['model'], profile.get('chunk_chars'), profile.get('chunk_target_tokens', 400))
            for chunk in prepared.split(text):
                check()
                yield chunk
