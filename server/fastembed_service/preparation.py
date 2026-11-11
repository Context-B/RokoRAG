# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Resolve publisher conventions against FastEmbed's actual cached tokenizer."""
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import os

from tokenizers import Tokenizer

from shared.embedding_policy import EmbeddingPolicy, EmbeddingPolicyError, PreparedModel, effective_limit, fingerprint


QUERY = 'Represent this sentence for searching relevant passages: '
# Exceptions are exact model identifiers and cite the publisher, never guesses
# from model names or natural-language catalog descriptions.
OVERRIDES = {
    **{f'BAAI/bge-{size}-en-v1.5'.lower(): (QUERY, '', f'https://huggingface.co/BAAI/bge-{size}-en-v1.5')
       for size in ('small', 'base', 'large')},
    **{f'snowflake/snowflake-arctic-embed-{size}': (QUERY, '', f'https://huggingface.co/Snowflake/snowflake-arctic-embed-{size}')
       for size in ('xs', 's', 'm', 'l')},
    'intfloat/multilingual-e5-large': ('query: ', 'passage: ', 'https://huggingface.co/intfloat/multilingual-e5-large'),
    'sentence-transformers/all-minilm-l6-v2': ('', '', 'https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2'),
    'sentence-transformers/all-minilm-l12-v2': ('', '', 'https://huggingface.co/sentence-transformers/all-MiniLM-L12-v2'),
}
FILES = ('config_sentence_transformers.json', 'sentence_bert_config.json')


class LocalTokenizer:
    def __init__(self, path):
        self.tokenizer = Tokenizer.from_file(str(path))
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()

    def count(self, text):
        return len(self.tokenizer.encode(text).ids)

    def offsets(self, text):
        return self.tokenizer.encode(text, add_special_tokens=False).offsets


def read_json(path):
    if not path.exists():
        return {}
    if path.stat().st_size > 1024 * 1024:
        raise EmbeddingPolicyError(f'Model metadata is too large: {path.name}')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise EmbeddingPolicyError(f'Invalid model metadata: {path.name}')
    return data


def resolve(model_name, backend, cache_dir, *, fetch_metadata=False):
    from fastembed.text.onnx_embedding import OnnxTextEmbedding
    from fastembed.text.pooled_embedding import PooledEmbedding
    from fastembed.text.pooled_normalized_embedding import PooledNormalizedEmbedding
    # These adapters accept plain text unchanged in embed(). Task routers,
    # custom code, and multimodal backends need their own verified adapter.
    if type(backend) not in (OnnxTextEmbedding, PooledEmbedding, PooledNormalizedEmbedding):
        raise EmbeddingPolicyError('This FastEmbed backend needs a verified preparation adapter before activation.')
    model_dir = Path(backend._model_dir)
    tokenizer_path = model_dir / 'tokenizer.json'
    tokenizer_hash = fingerprint(tokenizer_path.read_text(encoding='utf-8'))
    cache_dir = Path(cache_dir)
    manifest = cache_dir / 'rokorag-preparation-v1.json'
    identity = [model_name, model_dir.name, tokenizer_hash, type(backend).__name__, 'fastembed-0.8']
    cached = read_json(manifest)
    if cached.get('identity') == identity and (not fetch_metadata or cached.get('publisher_resolved')):
        policy = EmbeddingPolicy(**{**cached['policy'], 'provenance': tuple(cached['policy']['provenance'])})
        return PreparedModel(policy, LocalTokenizer(tokenizer_path))

    metadata = {name: read_json(model_dir / name) for name in FILES}
    provenance = [f'FastEmbed cached artifact: {model_dir.name}', 'tokenizer_config.json']
    if fetch_metadata:
        from huggingface_hub import HfApi, hf_hub_download
        from huggingface_hub.errors import EntryNotFoundError
        try:
            # Fetch declarative JSON only, pinning all files to the same commit.
            source = backend.model_description.sources.hf
            revision = (model_dir.name if source and source.lower() == model_name.lower()
                        and model_dir.parent.name == 'snapshots'
                        else HfApi().model_info(model_name, timeout=15).sha)
            provenance.append(f'https://huggingface.co/{model_name}/tree/{revision}')
            for name in FILES:
                try:
                    path = hf_hub_download(model_name, name, revision=revision, cache_dir=str(cache_dir), etag_timeout=15)
                    metadata[name] = read_json(Path(path))
                except EntryNotFoundError:
                    pass
        except Exception as error:
            raise EmbeddingPolicyError('Unable to resolve publisher metadata. Retry model activation when the publisher is reachable.') from error
    st = metadata['config_sentence_transformers.json']
    prompts = st.get('prompts') or {}
    if not isinstance(prompts, dict):
        raise EmbeddingPolicyError('Publisher prompt metadata must be a dictionary.')
    override = OVERRIDES.get(model_name.lower())
    if 'query' in prompts:
        query = prompts['query']
        default = st.get('default_prompt_name')
        document = next((prompts[k] for k in ('document', 'passage', 'corpus') if k in prompts),
                        prompts.get(default, '') if default else '')
        if override and (query, document) != override[:2]:
            raise EmbeddingPolicyError('Publisher prompts conflict with the verified model adapter; review before activation.')
        provenance.append('config_sentence_transformers.json: prompts')
    elif override:
        query, document, source = override
        provenance.append(source)
    else:
        raise EmbeddingPolicyError('Query/document instructions are unresolved. This model needs a documented adapter before activation.')
    if not isinstance(query, str) or not isinstance(document, str):
        raise EmbeddingPolicyError('Publisher embedding prompts must be strings.')
    tc = read_json(model_dir / 'tokenizer_config.json')
    # FastEmbed 0.8 uses both tokenizer max_length and model_max_length.
    limit = effective_limit(tc.get('max_length'), tc.get('model_max_length'),
                            metadata['sentence_bert_config.json'].get('max_seq_length'))
    policy = EmbeddingPolicy(model_name, fingerprint(identity), tokenizer_hash, limit,
                             query, document, tuple(provenance), type(backend).__name__ + ':fastembed-0.8')
    prepared = PreparedModel(policy, LocalTokenizer(tokenizer_path))
    prepared.inputs(['readiness check'], query=True)
    prepared.inputs(['readiness check'])
    cache_dir.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=cache_dir, prefix='.preparation-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump({'identity': identity, 'policy': asdict(policy),
                       'publisher_resolved': fetch_metadata or bool(st)}, stream)
        os.replace(temporary, manifest)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return prepared
