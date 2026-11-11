# Runtime model configuration

RokoRAG owns non-secret model sources and deployments in PostgreSQL. Native owns
provider API keys in Windows Credential Manager. The Bifrost model gateway's
RokoRAG adapter obtains keys through the shared Native gateway. The deployed
service retains the compatibility name `litellm`; that name does not denote a
separate Native identity. Provider keys are not model database fields or
deployment settings.

## Setup

1. Install matching Native and server releases and complete protocol 3 pairing.
   The deployment builds `Dockerfile.bifrost` and configures the model adapter to
   use the shared Native gateway. No SPIRE registration or per-service pairing
   is required.
2. In **Pipeline Config → AI Providers**, create a provider connection. Use the
   provider's API endpoint and select a new credential, an existing credential,
   or no credential for an unauthenticated local provider.
3. Select **Enter a new key** and enter it in the masked **API key** field, then
   save the source. To replace a key, choose **Edit / replace key** on the source,
   keep its existing credential selected, and enter the replacement. Leaving the
   field blank retains the existing key. Shared sources are listed beside the field.
   The Console forwards the key to Native storage; no separate application opens.
4. Choose **Check credential**, add a model associated with the source, and use
   **Test connection**. The test makes a small model request and can incur provider
   usage. Credential presence alone does not prove the provider accepts the key.
5. Select an applied embedding model for RokoRAG processing. FastEmbed is configured
   separately and does not require a provider credential.

RokoRAG's Console is the configuration authority. Bifrost's administrative UI is
not an alternative model/key editor: unmanaged deployments cannot execute through
the adapter. Model synchronization failures are visible as `failed`; use **Retry
application** after resolving connectivity. Pending or failed models reject calls.

## Effective timing and trust

| Change | Effective time |
|---|---|
| Enter or replace a Native key | New requests after Native saves it; no model-gateway restart. In-flight requests may finish with the previous key. |
| Edit a source endpoint or credential selection | New requests. An endpoint-bound credential must first be authorized for the new destination. |
| Edit a model or its source association | After successful model configuration application. Pending/failed configuration is unavailable until retried. |
| Adapter image or network configuration | Deployment replaces the affected services. |

Console normally stores keys and checks their status; credential consumers resolve
keys for use. Native authorizes these operations for the application as a whole,
not separately for each service. Services with access to the private gateway
network share its authority. See [Native pairing](NATIVE_PAIRING.md) for the
security boundary and consequences of a compromised trusted component.

Changing the endpoint selects a different Native credential binding, even when
reusing a credential reference. Enter a key for the new binding. This restriction
protects lookup; it does not constrain use of a raw key after resolution.

The adapter rejects caller-supplied provider connection overrides and reads applied
deployment/source configuration. Sync embedding requests carry the job UUID and
run number in internal request metadata. Bifrost validates that run against the
database and caches its provider credential in process memory, scoped by run,
credential reference, and endpoint. Concurrent misses share one Native lookup.
Models sharing that binding in the same run reuse the key. Requests without sync
metadata continue resolving keys per request; local sources without credentials
do not call Native.

Every cache use checks the authoritative run state and credential revision.
Before key replacement, Console invalidates the binding in PostgreSQL and marks
it as updating. After Native confirms the write, Console advances the revision
and makes the binding usable again. Updates for one binding are serialized. An
uncertain write leaves the binding blocked until the user retries replacement;
the old cached key is never used as a fallback. This applies to every run and
Bifrost process sharing the binding, even if saving source metadata later fails.
Already dispatched provider requests may complete with their existing key.

A background sweep removes and overwrites cached byte buffers for ended, paused,
superseded, or cancelled runs and changed credentials, normally within one second
plus database latency. Each request also removes its stale copy before use.
Entries expire after 30 minutes without use and the cache holds at most 256 run/
binding entries. Expiry, eviction, Resume, key replacement, and process restart
require another lookup. Each Bifrost replica has its own cache and initial lookup.
The cache survives a Native outage for an already loaded, still-valid run; a new
lookup or unavailable database validation fails closed. Python/SDK request strings
cannot be reliably zeroed; buffer overwriting is not a secure-memory guarantee.
Credential caching belongs to the RokoRAG adapter. Do not infer SDK/client-cache
behavior from the retained `litellm` service name. See the
[Bifrost runtime](../deployment/bifrost/README.md) for adapter architecture.


Apply AI migration `004_credential_cache_epochs.sql` and indexing migration
`023_provider_pause.sql` before deploying the updated Console, worker, and Bifrost.
Only non-secret invalidation metadata is persisted. Native remains the persistent
keeper of provider keys.

Native credential Resolve retries only gRPC UNAVAILABLE, DEADLINE_EXCEEDED, and
RESOURCE_EXHAUSTED: three total attempts, each with a five-second deadline, and
jittered waits of 0.25–0.5 then 0.5–1 seconds. Concurrent cache misses share that
retry sequence. Writes and status checks are not automatically retried; missing
credentials, denied access, and other permanent read errors return immediately.
Credential acquisition failures are identified in Bifrost responses so the sync
worker pauses the batch without repeating the exhausted retry sequence or marking
the file failed. Resume retries the interrupted work. Standalone file tasks keep
their existing bounded worker retry/failure behavior. Already dispatched requests
may finish while other workers observe the pause.

Source deletion is blocked while deployments reference it. Removing a source does
not delete its Native key, which may be shared. Key deletion is not exposed in this
iteration. A replacement that the provider rejects must be replaced again; use the
connection test to verify it.

The Pipeline Config model list inventories the authoritative RokoRAG registry and
Bifrost routing records. Application deployment names are unique in
`ai.model_deployments`; models route by deployment UUID. Obsolete Bifrost records
can be deleted; models referenced by an embedding profile cannot be deleted until
that selection is cleared or replaced. Failed cleanup remains visible for retry.
Old `litellm` SQL migrations are retained history, not Bifrost's active catalog.


The key is never prefilled or returned to the browser. The Console receives it
transiently and forwards it over the authenticated Native connection; it does not
persist it in PostgreSQL, Bifrost model definitions, deployment settings, or logs.
If Native storage fails or does not confirm success, source settings remain
unchanged. If Native saves the key but the database update fails, the Console
reports that partial success; sources already sharing the binding use the new key.
A timeout can leave the Native write outcome unknown, so retry rather than assume
the old key remains active.

## Development reset

There is no legacy model mode or adoption/migration workflow. After deploying the
schema and adapter, run this explicitly in the Console container when replacing
old development configuration:

```sh
python -m console.reset_ai --reset-development-ai
```

This removes Bifrost deployments, RokoRAG model/source records, and cloud embedding
selections. It does not erase Native keys, FastEmbed configuration, source files,
or unrelated infrastructure state. Recreate sources/models and choose a new
embedding model; incompatible existing vectors require re-indexing through the
normal embedding-change workflow. Deployment never runs this reset automatically.

MCP continues to expose retrieval tools without a provider API key. Tunnel
credentials and lifecycle are managed separately in Chat clients.

## Validation

Cloud provider connections are identified in the UI by provider and endpoint.
Local providers require a custom name (1–120 characters), unique without regard
to case; the UI and database enforce this. Local names label providers in the
list and model selectors, while models still reference connections by UUID.
The provider list shows model usage counts. Remove is disabled for providers
in use, and the backend checks references under a row lock before removal.
Apply AI migrations
`005_remove_connection_names.sql` and `006_local_provider_names.sql`, then deploy the updated Console and Bifrost
images together; existing connection IDs and model references remain unchanged.

Cloud embedding HTTP 429 responses use bounded exponential backoff with jitter,
waiting at least the provider's `Retry-After` interval (seconds or HTTP date).
File processing retries wait 30–60 seconds after the first transient failure and
60–120 seconds after the second, 600 seconds after the third, and 3,600 seconds
after the fourth. Parser and embedding retries share this policy
and failure budget; a longer cloud `Retry-After` takes precedence.
During these waits the batch displays **Backing off** with an active **Resume**
button. Resume clears the shared deadline and resets worker retry budgets, so
another failure starts at 30–60 seconds again. Automatic deadline expiry does not
reset the retry schedule. Deadlines are stored in PostgreSQL and observed by all
workers; a resume epoch prevents stale worker responses from restoring an old wait.
After the shared per-file budget reaches five transient failures, including
parser or embedding timeouts and cloud 429 responses, the batch pauses rather
than recording a terminal file failure. All workers for that batch wait before further work; already issued
requests may finish. Discovery can continue queuing files, but paused workers do
not issue new embedding requests. The Console displays the reason and a Resume
button. Resume keeps the same run, completed results, and pending deliveries and
retries the interrupted work. Interrupted parser streams restart the same file;
the pending delivery has no completion receipt. Cancel remains available. The pause survives worker
restarts; broker redelivery can restart an interrupted file, but completed files
retain their receipts. Other batches are unaffected. HTTP 422 is a non-retryable
validation error. Standalone file tasks retain bounded retry/failure behavior.

Deploy indexing migrations `023_provider_pause.sql` and `024_retry_backoff.sql`
before starting the updated API and workers, and deploy the updated Console.

`tests/test_bifrost_adapter.py` covers adapter behavior;
`tests/test_bifrost_integration.py` exercises the runtime against provider fixtures. It covers OpenAI chat/embeddings, Anthropic,
authenticated/unauthenticated local sources, rotation, concurrency, overrides, and
Native outages. `tests/test_model_source_store.py` requires an isolated PostgreSQL
database named `rokorag_source_test` via `MODEL_SOURCE_TEST_DATABASE_URL`; it recreates
the AI schema. Native tests cover purpose/destination binding and application authorization policy.
