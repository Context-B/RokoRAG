"""Provider catalog pinned to Bifrost v2.3.2 (core/schemas/bifrost.go).

Availability describes RokoRAG's chat/embedding and Native credential support,
not the set of operations offered by the upstream provider.
"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Provider:
    label: str
    endpoint: str = ''
    unavailable: str = ''
    key_optional: bool = False


PROVIDERS = {
    'openai': Provider('OpenAI', 'https://api.openai.com/v1'),
    'anthropic': Provider('Anthropic', 'https://api.anthropic.com'),
    'azure': Provider('Azure OpenAI', unavailable='Requires Azure resource and authentication configuration not yet supported by Native.'),
    'bedrock': Provider('AWS Bedrock', 'https://bedrock-runtime.us-east-1.amazonaws.com'),
    'bedrock_mantle': Provider('AWS Bedrock Mantle', unavailable='Requires AWS region and credential configuration not yet supported by Native.'),
    'cerebras': Provider('Cerebras', 'https://api.cerebras.ai'),
    'cohere': Provider('Cohere', 'https://api.cohere.ai'),
    'deepseek': Provider('DeepSeek', 'https://api.deepseek.com'),
    'gemini': Provider('Google Gemini', 'https://generativelanguage.googleapis.com/v1beta'),
    'groq': Provider('Groq', 'https://api.groq.com/openai'),
    'mistral': Provider('Mistral', 'https://api.mistral.ai'),
    'ollama': Provider('Ollama', key_optional=True),
    'opencode-go': Provider('OpenCode Go', 'https://opencode.ai/zen/go'),
    'opencode-zen': Provider('OpenCode Zen', 'https://opencode.ai/zen'),
    'parasail': Provider('Parasail', 'https://api.parasail.io'),
    'perplexity': Provider('Perplexity', 'https://api.perplexity.ai'),
    'sgl': Provider('SGLang', key_optional=True),
    'vertex': Provider('Google Vertex AI', unavailable='Requires Google project, location and credential configuration not yet supported by Native.'),
    'openrouter': Provider('OpenRouter', 'https://openrouter.ai/api'),
    'elevenlabs': Provider('ElevenLabs', unavailable='Audio operations are not exposed by the RokoRAG model gateway.'),
    'huggingface': Provider('Hugging Face', 'https://router.huggingface.co'),
    'nebius': Provider('Nebius', 'https://api.tokenfactory.nebius.com'),
    'xai': Provider('xAI', 'https://api.x.ai'),
    'replicate': Provider('Replicate', 'https://api.replicate.com'),
    'vllm': Provider('vLLM', key_optional=True),
    'runway': Provider('Runway', unavailable='Image/video operations are not exposed by the RokoRAG model gateway.'),
    'runware': Provider('Runware', unavailable='Image/video operations are not exposed by the RokoRAG model gateway.'),
    'fireworks': Provider('Fireworks', 'https://api.fireworks.ai/inference'),
    'sarvam': Provider('Sarvam', 'https://api.sarvam.ai'),
    'wafer': Provider('Wafer', 'https://pass.wafer.ai/v1'),
    'github-copilot': Provider('GitHub Copilot', unavailable='Requires GitHub token exchange support not yet integrated with Native.'),
    'databricks': Provider('Databricks', unavailable='Requires workspace/key configuration not yet supported by Native.'),
    'cloudflare': Provider('Cloudflare Workers AI', unavailable='Requires account/key configuration not yet supported by Native.'),
    'typesafe': Provider('Typesafe', 'https://api.typesafe.ai'),
    'local': Provider('Local / OpenAI-compatible', key_optional=True),
}

# Only these upstream providers can have independently named configurations.
CUSTOM_BASES = {'openai', 'anthropic', 'bedrock', 'cohere', 'gemini', 'huggingface', 'replicate', 'typesafe'}


def bedrock_region(endpoint):
    """Region and credential destination must describe the same public AWS host."""
    match = re.fullmatch(r'https://bedrock-runtime\.([a-z]{2}-[a-z]+-\d+)\.amazonaws\.com', endpoint)
    if not match:
        raise ValueError('Use a public regional Bedrock runtime endpoint, e.g. https://bedrock-runtime.us-east-1.amazonaws.com.')
    return match[1]


def validate_bedrock_model(model):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]*', model) or model.startswith('arn:'):
        raise ValueError('Enter a Bedrock model ID or inference profile ID without a region prefix or ARN.')


def provider_label(value):
    return PROVIDERS[value].label if value in PROVIDERS else value
