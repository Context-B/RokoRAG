# Documentation notes

Notes to incorporate into user-facing setup and troubleshooting documentation.

## Cohere through the OpenAI-compatible connection

RokoRAG can route requests to Cohere's OpenAI-compatible API. In **Pipeline Config → AI Providers**, configure the connection as follows:

| Field | Value |
| --- | --- |
| Provider | OpenAI / OpenAI-compatible |
| Endpoint | `https://api.cohere.ai/compatibility/v1` |
| API key | The user's Cohere API key, entered through the Console and stored by Native |
| API version | Leave blank |

The `/v1` segment is part of the endpoint URL. It must not be entered in the separate **API version** field. In the current RokoRAG Bifrost adapter, that field is supported only for Anthropic connections, where it supplies the `anthropic-version` header.

### Troubleshooting: model saved but application failed

If the Cohere connection has an API version set, adding or applying a model fails with:

```text
API version is supported only for Anthropic connections. Clear it for this provider.
```

This error comes from RokoRAG's adapter before it contacts Cohere. It does not establish that the Cohere API key or model is invalid.

To recover:

1. Edit the connection under **AI Providers**.
2. Clear **API version** and verify the complete endpoint above.
3. Save the connection.
4. Return to **Models** and retry application of the existing saved model. Do not create a duplicate.
5. Run **Test connection** to verify the provider key and model with a real request.

The reported model was `embed-english-light-v3.0`. The configuration error prevented a live provider test; successful Cohere embedding operation has not yet been confirmed in this investigation.

Provider reference: [Cohere OpenAI compatibility API](https://docs.cohere.com/docs/compatibility-api).
## Native Bifrost provider selection

## Chunking for other embedding models

The Embeddings page uses a 400 cl100k_base reference-token default and verified
model tokenizer settings when available. For unverified cloud models it also offers
an optional **Maximum characters per chunk** (32–32768). Consult the provider's
recommended chunk size and input limit; a token limit is not a character limit.
Test a small collection. This setting does not configure a provider's authentication,
embedding dimensions or special task requirements.

The fallback preserves source text, prefers paragraph/sentence boundaries and
overlaps adjacent chunks. It does not silently truncate long inputs. Search
queries exceeding the configured character size are rejected with a shortening
message. The setting is saved with the embedding profile and follows indexing,
search and rebuilds. Changing it prompts for a rebuild when documents are indexed;
the existing index stays active until the replacement finishes. Known models keep
their automatic tokenizer settings. No new per-model code release is needed to
use this character-based fallback.

Deployment requires database migration `ai/014_manual_embedding_chunks.sql` and
updated Console/application/worker images.

## AWS Bedrock connection

AWS Bedrock is now enabled with Bedrock API-key authentication. Select AWS Bedrock,
enter the AWS region, and paste a **Bedrock bearer API key**, not a Cohere key or AWS
access key ID. The regional endpoint is generated automatically. Native stores
the secret; editing without replacing it keeps the existing key. Changing regions
requires entering the key for the new endpoint.

Add/apply a model with its Bedrock model ID (`cohere.embed-v4:0`, for example) or
inference profile ID. Then use the provider Test action. The AWS account must have
the necessary model access and invocation permissions in the selected region.

Current authentication is API-key only: IAM roles, AssumeRole, access-key/secret
pairs and session tokens need further integration. Private endpoints and resource
ARNs are not supported. Bedrock Cohere indexing can use the manual character
chunk-size fallback; gateway embeddings and chat are separate capabilities.

## Other providers

The provider list now includes Bifrost's full pinned catalog. Enabled named entries
use the matching Bifrost adapter. Entries requiring authentication or operations
not yet integrated are disabled with a reason; they are not working connections.

For native **Cohere**, use `https://api.cohere.ai` and leave API version blank.
An existing OpenAI-compatible Cohere connection instead uses
`https://api.cohere.ai/compatibility/v1`; retain that endpoint until deliberately
recreating it as a Cohere connection. Bifrost performs request/response conversion
for the native connection. Cohere performs compatibility conversion for the latter.
Native Cohere embeddings distinguish `search_query` from `search_document`.
Gateway support does not establish indexing readiness: cloud embedding preparation
supports the existing OpenAI embedding models and native Cohere
`embed-english-light-v3.0`. Other cloud embedding models use the 400 cl100k_base
reference-token default, with an optional additional character limit and a warning
that their native token budget has not been verified.

For Cohere English Light v3, select the **Cohere** provider and
`embed-english-light-v3.0`, with **384 dimensions**. The application ships Cohere's
pinned tokenizer and splits documents within the API's 508-content-token limit
(the advertised model context is 512 tokens). Queries use `search_query`;
documents use `search_document`.
No text prefixes are added, and the gateway disables silent provider truncation.
Rebuild/redeploy Console, application/workers and Bifrost to install the policy,
tokenizer dependency and gateway behavior. Then reselect/apply the Cohere model.

Providers that Bifrost cannot assign custom names share one endpoint configuration
per gateway process. Conflicting endpoints are rejected, and changing one requires
a gateway restart. Credentials remain resolved separately from Native per request.

## Chunk size and recovery

Parallel index behavior, the 99% switching rule, full rebuilds versus re-indexing,
source outages, rollback, capacity checks, and deployment requirements are documented
in [Model changes and parallel indexes](../configure/models/index-rebuilds.md).

New indexing and model rebuilds target 400 cl100k_base reference tokens per chunk,
including configured document prefixes. The model's native preparation still runs
afterwards and can split smaller. This is a retrieval-size default, not a claim that
all models count tokens identically. Small known budgets and unverified cloud
budgets show warnings in Embeddings. Existing manual character limits are retained.

Explicit input-too-long failures are isolated to individual chunks, then retried
as smaller source-text slices. Text and vectors are persisted together; we never
save the original unsplit text with a subchunk vector. Recovery is bounded and
does not treat rate limits, authentication failures, or arbitrary HTTP 400 errors
as size errors. Search queries are not split. Recovery does not restore discarded
Docling metadata or change hierarchical parsing into hybrid chunking.

Indexing shows a running percentage across normal indexing and embedding rebuilds:
original chunks confirmed oversized / original chunks attempted. Successfully
recovered overflows still count. Diagnostic batch isolation and split retries do
not add to the denominator. Native preprocessing splits are not rejections and
are excluded. A later reattempt of a document is a new attempt. Statistics update
when a batch completes or fails; interrupted processes may lose their in-flight
batch's statistics. Reset counters starts a new epoch and excludes pre-reset
in-flight batches. Migration indexing/030 is required; counters survive restarts.

The new reference chunking revision is frozen into rebuild preparation identity.
Cancel and reapply any pre-update pending rebuild to use the new policy. Previously
published vectors remain searchable; existing content is not automatically rebuilt
merely by installing this update. Deploy the migration, Console and workers together.
