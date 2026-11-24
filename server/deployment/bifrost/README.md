# RokoRAG model gateway

The release copies `/app/main` from the public Apache-2.0 Bifrost v2.3.2 image,
pinned by digest in `deployment/Dockerfile.bifrost`. No LiteLLM package or image
is used. The accompanying upstream LICENSE and THIRD_PARTY_NOTICES are shipped
with the binary. Dependency licenses still require the usual release review.

The container runs as UID/GID 1000. RokoRAG's adapter listens internally on 4000;
Bifrost listens only on loopback 8080. Neither the Bifrost API nor its dashboard
is published by Traefik. Model management uses Console's existing authorization.

`ai.model_sources` and `ai.model_deployments` remain authoritative. Existing IDs,
embedding selections and indexed data survive the change. Use
`http://bifrost:4000`, `BIFROST_URL`, and `BIFROST_MASTER_KEY` for new
configuration. Existing settings and Swarm secret references map to their
BiFrost names on upgrade. Migration 039 updates embedding profile identifiers
and index snapshots. The retired LiteLLM tables remain available as historical data.

Provider credentials are resolved from Native, retaining the run-scoped cache
and its invalidation checks. Bifrost receives them only on inference requests.
Dynamic providers have a deliberately unusable `rokorag-runtime-required` key
record to initialize Bifrost; it is replaced by the per-request direct key.
Providers that support custom names use immutable hashed configurations, so edits
cannot reroute another in-flight request. Other native providers share one endpoint
configuration per provider per gateway process; conflicting configurations are
rejected. Restart the gateway after changing such an endpoint. Different credentials
can share the same endpoint. The adapter rejects caller routing/key overrides.
Bifrost request/content logging is disabled, and provider errors and SSE events
are redacted before returning them. Child-process failure stops the container.

The provider selector lists all 34 providers from the pinned Bifrost release plus
local OpenAI-compatible servers. `shared/model_providers.py` defines availability
and native endpoint defaults. Cohere, Gemini, Mistral, Groq, DeepSeek and the other
enabled named providers use their Bifrost adapters, not the generic OpenAI adapter.
Cohere uses `https://api.cohere.ai` and native `/v2/embed` conversion. Query requests
carry `search_query`; indexed documents carry `search_document`.
This verifies gateway transport, not indexing readiness: cloud indexing preparation
defines tokenizers and limits for the existing OpenAI embedding models and
native Cohere `embed-english-light-v3.0` (384 dimensions, 508 usable content tokens)
in `shared/cloud_embedding_policy.py`. Indexing targets 400 cl100k_base reference
tokens before applying native limits. Other cloud embedding models use that
reference default with an optional administrator-supplied character limit.
The reference default does not establish their native token budget or task instructions.
Confirmed input-too-long failures are isolated, split and retried with bounded recovery.
Migration `indexing/030_embedding_overflow_stats.sql` enables resettable indexing counters.

Azure, Bedrock Mantle, Vertex, GitHub Copilot, Databricks and Cloudflare
remain disabled: their structured credentials or token exchange are not supported
by the current Native/direct-key flow. ElevenLabs, Runway and Runware are disabled
because their media operations are not exposed here. These entries explain the
missing support; listing them does not mean they are usable. Ollama, SGLang and
vLLM accept user-supplied endpoints and optional credentials.

### AWS Bedrock

Choose AWS Bedrock, enter the AWS region and a **Bedrock API key (bearer token)**.
The console derives `https://bedrock-runtime.<region>.amazonaws.com`; Native stores
the key bound to that endpoint. Changing the region requires authorizing the new
endpoint with its key. Existing keys retain the same keep/replace and cache
invalidation behavior as other providers. No additional Native release is required.

Add a model using its Bedrock ID, such as `cohere.embed-v4:0`, or a supported
inference profile ID, such as `us.cohere.embed-v4:0`. Do not add `bedrock/`, a region
prefix, or an ARN. The adapter adds the configured region to Bifrost's internal
model route; the direct-key mechanism supplies the bearer token for each request.
Only the region and an unusable placeholder key enter Bifrost's configuration.
Model access, regional availability and invocation permissions remain AWS account
requirements. Use the provider Test action after adding and applying a model.

This connection currently supports public commercial AWS regional endpoints and
Bedrock bearer tokens. AWS access-key/secret pairs, session tokens, IAM roles,
AssumeRole, private VPC endpoints, GovCloud/China endpoints and resource ARNs are
not supported by this integration. Do not paste an AWS access key ID as an API key.
Other embedding models, including Bedrock Cohere models, can use the manual character
chunk-size fallback described above when automatic preparation is unavailable.

References: [Bifrost Bedrock](https://docs.getbifrost.ai/providers/supported-providers/bedrock),
[AWS model access](https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html).

The Bedrock integration test requires an isolated container with `--network none`
and `--add-host bedrock-runtime.eu-west-1.amazonaws.com:127.0.0.1`. It runs a TLS mock
on port 443 with a temporary test CA and exercises the real Bifrost binary. It
does not call AWS or verify a customer's permissions/model access.

Migration `ai/013_bifrost_providers.sql` expands the registry constraints while
preserving existing connections. API-version overrides are Anthropic-only. Local chat tool
calling still depends on the model/server's compatibility; this change does not
claim a native LM Studio transport or repair malformed model tool calls.

`catalog.json` is a fixed metadata snapshot from https://getbifrost.ai/datasheet,
retrieved 2026-10-23, SHA-256
`89b60a8ee3177be8c7112e91fdbf409c472384789dc9789e3ba8ce396e1fbc7e`.
It supplies model purpose and embedding dimensions to the existing Console/API
contract. It is not model weights or a guarantee of current model capabilities.
Unknown models retain unknown metadata. Updating it is an explicit release task.
Bifrost uses empty local pricing/parameter catalogs, disables MCP catalog sync,
and can start with no network access; it does not download catalogs at startup.

Build with `docker build -f deployment/Dockerfile.bifrost -t rokorag-bifrost:test .`.
Run policy tests in `tests/test_bifrost_adapter.py` and cache tests in
`tests/test_run_credentials.py`. `tests/test_bifrost_integration.py` runs inside a
started gateway container with `BIFROST_INTEGRATION=1` and `PYTHONPATH=/app`; it
uses loopback mock providers and fixture credentials against the real binary.
Real hosted-provider and local-model acceptance testing remains separate.
