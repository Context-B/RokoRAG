"""Exercise deployed parsing and document embeddings for the Console's first-run check.

verify_pipeline reads a packaged Markdown fixture, calls Docling and the selected
embedding service, and returns non-secret profile metadata without creating index rows.
"""
from pathlib import Path
from time import monotonic
from uuid import uuid4

from app.dataservices.docling_api_client import DoclingApiClient
from app.services.embedding_preparation import prepare_chunks, resolve_preparation
from app.services.embedding_service import EmbeddingService
from app.services.pipeline_steps import _embed_local_batch, _resolve_embedding_profile


def verify_pipeline():
    """Return the verified route, model and dimensions, or identify the failing stage."""
    path = Path(__file__).with_suffix('.md')
    expected = path.read_text(encoding='utf-8').strip()
    # A busy parser ordinarily retries for a whole indexing job. An interactive
    # test should instead return control to the operator after one minute of queuing.
    deadline = monotonic() + 60

    def check():
        """Abort repeated admission attempts once the interactive wait expires."""
        if monotonic() >= deadline:
            raise TimeoutError('Parser is busy.')
    try:
        chunks = list(DoclingApiClient().iter_chunks(str(path), check=check))
        if expected not in ' '.join(chunks):
            raise ValueError('Fixture text missing.')
    except Exception as error:
        raise ValueError('Docling could not extract the test passage. Check parsing options and model readiness, then retry.') from error
    try:
        profile = resolve_preparation(_resolve_embedding_profile())
        parts = list(prepare_chunks(chunks, profile, lambda: None, lambda operation: operation()))
        if not parts:
            raise ValueError('No prepared text.')
        model = str(profile['model_reference'])
        dimensions = profile['vector_dimensions']
        if profile['route_type'] == 'local_fastembed':
            attempt = str(uuid4())
            context = dict(embedding_request_id=attempt, generation_id=attempt,
                           file_path=path.name, chunk_index=0, chunk_count=len(parts))
            vectors = _embed_local_batch(parts, model, dimensions, context,
                                         preparation_id=profile['preparation']['preparation_id'])
        else:
            vectors = EmbeddingService().embed_cloud_batch(parts, model, dimensions, chunk_chars=profile.get('chunk_chars'),
                                                           chunk_target_tokens=profile['chunk_target_tokens'])
        if len(vectors) != len(parts) or any(len(vector) != dimensions for vector in vectors):
            raise ValueError('Unexpected embedding dimensions.')
    except Exception as error:
        raise ValueError('Embedding the test passage failed. Check model readiness, provider credentials and vector dimensions, then retry.') from error
    return {'route': profile['route_type'], 'model': model, 'dimensions': dimensions}
