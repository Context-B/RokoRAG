# Bifrost replacement evaluation

> Historical design/validation record. Statements of proposed or then-current behavior
> below are not the current runtime contract. Use [Bifrost runtime](../../../server/deployment/bifrost/README.md) and [model sources](../../configure/models/model-sources.md).
> Use the current operator guides and release-specific acceptance evidence when assessing deployment readiness.

Date: 2026-10-23. This is an isolated compatibility evaluation, not a production replacement or a complete license/security audit.

## Evaluated artifact

- Image: `maximhq/bifrost:v2.3.2`
- Index digest: `sha256:f5b18826349fe9e1c402c10d19f1cbb5567a3c800ad928580d07f72e69106ec7`
- Tested platform: Linux AMD64, child digest `sha256:d53775fd4b1d444c350443d2487ceb8aa8c0bab722cd5dc7b0001a7fa88ecd7f`
- Source tag: `transports/v2.3.2`, commit `a05ea20e68bf116a35e9f05b1a3d749624b3935e`
- Image user: `1000:0`. Startup passed with all capabilities dropped and no-new-privileges enabled.

## Method

A disposable Docker container ran with `--network none`, no published ports, no production volumes, and no real credentials. A standalone Go mock provider ran on loopback port 8081 inside that container. A Go client exercised Bifrost on port 8080. The mock recorded outgoing URLs, headers and bodies in memory. It rejected unexpected endpoint paths on the final runs.

Local pricing and model-parameter sample catalogs from the pinned upstream source enabled startup without internet access. A clean startup without these files failed while fetching the pricing catalog. Production packaging must include suitable catalogs, not rely on these small test samples.

Test configuration used `client.allow_direct_keys: true`, empty configured provider key lists, `x-bf-direct-key: true`, and a synthetic bearer credential on each authenticated request. OpenAI, Anthropic, and a custom OpenAI-compatible provider used loopback endpoints. Retries were disabled; the OpenAI request timeout was two seconds.

Two final runs checked the same 14 request cases: one with request logging enabled and content logging disabled; another on fresh storage with request logging disabled. Assertions checked status codes, SSE termination/content, embedding indices, credential changes, provider paths, upstream request count, and discarded body overrides. SQLite tables were queried after orderly shutdown; console logs were checked separately.

Local investigation artifacts are under ignored `.local/`: `bifrost-probe.go`, test configuration files, `bifrost-verification-results.txt`, `bifrost-no-logging-results.txt`, and database snapshots. These contain dummy credentials only and are not release artifacts.

## Results

| Check | Observed result |
|---|---|
| OpenAI chat | HTTP 200; message and usage translated successfully |
| OpenAI streaming | SSE content chunks, stop chunk and `[DONE]` received |
| Single and batch embeddings | HTTP 200; values, batch indices and requested dimensions preserved in the tested request/response path |
| Anthropic through OpenAI-compatible API | Request became `/v1/messages` with `x-api-key`; response translated to chat completion |
| Custom OpenAI-compatible provider | Correct custom endpoint prefix and bearer credential |
| Credential changed between requests | Next upstream request used the new value without restarting Bifrost |
| Missing credential | HTTP 401; no mock-provider request |
| Unknown provider | HTTP 400; no mock-provider request |
| Provider 401 | HTTP 401 retained |
| Provider 429 | HTTP 429 and `Retry-After: 7` retained |
| Provider timeout | HTTP 504 after approximately two seconds |
| Body `api_base` / `api_key` overrides | Did not change outgoing endpoint/key and were absent from provider request body |
| Provider error echoes credential | **Failed confidentiality requirement:** returned the dummy credential unchanged |
| Request logs enabled, content logging disabled | **Failed persistence requirement:** echoed credential stored in `logs.error_details` and `logs.content_summary` |
| Request logs disabled on fresh storage | Zero request-log rows; no dummy credential found in queried config/log tables or captured console logs |

The missing-credential and unknown-provider cases produced no upstream requests: 14 client cases yielded 12 mock-provider requests. These tests do not establish that every possible header/body routing override is blocked.

## Required integration behavior

1. Retain RokoRAG as the authority for model IDs, source endpoints, active/applied state, and Native credential lookup. Bifrost's model/provider management APIs are not replacements for our existing LiteLLM API calls without adaptation.
2. Keep the existing Native credential cache invalidation and run-scoped behavior. The direct-key test only proves Bifrost uses the credential supplied for that request; it does not test Native lookup or our cache.
3. Use a trusted adapter to reject client-supplied connection/credential overrides and construct Bifrost requests. Restrict access to Bifrost so callers cannot bypass this policy or reach its management APIs.
4. Explicitly map endpoint semantics. Bifrost's OpenAI provider appends `/v1/chat/completions` or `/v1/embeddings`; copying a LiteLLM endpoint ending in `/v1` produced `/v1/v1/...`. Normalize known endpoint forms or use explicit custom-provider path configuration for other layouts.
5. Disable Bifrost request logging for the initial integration (`client.enable_logging: false`), with content logging, raw-body capture, per-request storage overrides and console error dumps disabled as well. Content logging disabled alone does not protect provider error text.
6. Redact the actual request credential from provider errors before returning or logging them. Preserve status, safe diagnostic text, and Retry-After. This must cover streaming error events as well as ordinary HTTP errors; do not buffer whole document/chat streams merely to sanitize errors.
7. Provide safe diagnostics through RokoRAG. Disabling Bifrost request logging must not recreate the earlier undiagnosable-error problem.
8. Bundle pricing/model catalogs for offline startup. Disable unnecessary telemetry and independently verify any observability exporter before enabling it.

## Scope and remaining gates

The current source model accepts OpenAI, Anthropic and local/OpenAI-compatible providers; those were tested with synthetic upstream responses. Azure/cloud-specific credentials were not tested and are not part of that current source model.

Before replacing LiteLLM, implement and test the adapter end to end with Native unavailable, key replacement, disabled models, model CRUD/reconciliation, caller override attempts, streaming cancellation/error events, and sanitized observability. Real provider smoke tests, tool calls/structured responses, concurrent load and memory-retention analysis remain outstanding. No production configuration changed during this evaluation.

## Pinned source references

- [Provider configuration](https://github.com/maximhq/bifrost/blob/transports/v2.3.2/docs/deployment-guides/config-json/providers.mdx)
- [Direct-key extraction](https://github.com/maximhq/bifrost/blob/transports/v2.3.2/transports/bifrost-http/lib/ctx.go)
- [OpenAI URL construction](https://github.com/maximhq/bifrost/blob/transports/v2.3.2/core/providers/openai/openai.go)
- [Logging/error handling](https://github.com/maximhq/bifrost/blob/transports/v2.3.2/plugins/logging/main.go)
- [Offline pricing example](https://github.com/maximhq/bifrost/tree/transports/v2.3.2/examples/configs/withlocalpricingfiles)

## Implementation follow-up

The replacement is implemented in `bifrost_adapter` and
`deployment/Dockerfile.bifrost`; see `deployment/bifrost/README.md` for the runtime
boundary and compatibility names. Compose/Swarm now build the public Bifrost
binary with the RokoRAG adapter, without LiteLLM. Console owns model management.
The private Bifrost process uses disposable state and no real stored provider keys.
The dynamic-provider API requires a placeholder key record to initialize routing;
real-process tests verify that direct keys, including replacements, reach the provider.

Tests cover saved model selection, disabled/unapplied records, blocked overrides,
Native lookup failure, endpoint changes, escaped-key redaction, streaming tool
deltas, catalog projection, and the existing run-cache invalidation behavior.
The real container is exercised with network disabled and synthetic loopback
OpenAI/Anthropic providers. This does not replace real provider/model acceptance
checks, ARM64 validation, or a complete dependency redistribution audit.
