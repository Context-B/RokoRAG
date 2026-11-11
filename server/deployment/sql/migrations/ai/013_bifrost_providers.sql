-- migrate:up
ALTER TABLE ai.model_sources DROP CONSTRAINT model_sources_provider_check;
ALTER TABLE ai.model_sources ADD CONSTRAINT model_sources_provider_check CHECK (provider IN (
    'openai', 'anthropic', 'local', 'azure', 'bedrock', 'bedrock_mantle',
    'cerebras', 'cohere', 'deepseek', 'gemini', 'groq', 'mistral', 'ollama',
    'opencode-go', 'opencode-zen', 'parasail', 'perplexity', 'sgl', 'vertex',
    'openrouter', 'elevenlabs', 'huggingface', 'nebius', 'xai', 'replicate',
    'vllm', 'runway', 'runware', 'fireworks', 'sarvam', 'wafer',
    'github-copilot', 'databricks', 'cloudflare', 'typesafe'
));
ALTER TABLE ai.model_sources DROP CONSTRAINT model_sources_check;
ALTER TABLE ai.model_sources ADD CONSTRAINT model_sources_check
    CHECK (provider IN ('local', 'ollama', 'sgl', 'vllm') OR credential_id IS NOT NULL);

-- migrate:down
-- Validation refuses rollback while connections using new providers exist.
ALTER TABLE ai.model_sources DROP CONSTRAINT model_sources_provider_check;
ALTER TABLE ai.model_sources ADD CONSTRAINT model_sources_provider_check
    CHECK (provider IN ('openai', 'anthropic', 'local'));
ALTER TABLE ai.model_sources DROP CONSTRAINT model_sources_check;
ALTER TABLE ai.model_sources ADD CONSTRAINT model_sources_check
    CHECK (provider = 'local' OR credential_id IS NOT NULL);
