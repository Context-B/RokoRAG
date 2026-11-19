from unittest.mock import Mock

from app.dataservices.litellm_model_service import LiteLlmModelService, LiteLlmModelReference
from app.services.embedding_service import EmbeddingService


def test_search_query_purpose_reaches_gateway_without_changing_document_default():
    """
    GIVEN the embedding provider purpose case configured with model and client.
    WHEN service.embed_cloud() runs.
    THEN service.embed_cloud() equals [0.1, 0.2] and body['input'] equals ['hello'].
    """
    model = LiteLlmModelReference('fixture-id', 'cohere/embed-english-light-v3.0', 'embedding', 2, True)
    client = LiteLlmModelService()
    client.get_model = Mock(return_value=model)
    client._request = Mock(return_value={'data': [{'index': 0, 'embedding': [0.1, 0.2]}]})
    service = EmbeddingService(profile_service=Mock(), litellm_model_service=client)
    for purpose in ('query', 'document'):
        assert service.embed_cloud('hello', model.model_id, 2, input_type=purpose) == [0.1, 0.2]
        body = client._request.call_args.args[2]
        assert body['input'] == ['hello']
        assert body.get('metadata', {}).get('rokorag_embedding_input_type', 'document') == purpose
