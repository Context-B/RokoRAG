# Historical Temporal pipeline validation - 2026-09-11

This report records a superseded implementation. Temporal was removed in favor
of RabbitMQ; none of its workflow, worker or cutover instructions describe the
current runtime. Results below are retained only as dated historical evidence.
See [current architecture](../../develop/architecture.md) and [RabbitMQ validation](rabbitmq-validation.md).

The implementation removes per-file workflows, legacy dispatchers, replay
compatibility, cutover probes and compatibility workers. Sixty-four shared
Temporal workflows order requests by canonical path. Chunk work uses standalone
Temporal activities and separate parsing, embedding and indexing workers.
Completion monitoring cannot occupy the scan/enqueue pool.

## Code reduction

Counts include new source files and exclude temporary benchmark logs.

| Area | Added lines | Deleted lines | Net reduction |
| --- | ---: | ---: | ---: |
| Application, shared code, FastEmbed | 390 | 1,207 | 817 |
| Deployment code, configuration, migrations and documentation | 175 | 924 | 749 |
| Tests and test documentation | 394 | 941 | 547 |

Runtime and deployment together are **1,566 lines smaller**. No source was
minified to obtain this reduction.

## Checks

- Python compilation passed.
- Unit discovery: 412 tests, 395 passed, 17 opt-in tests skipped; branch-enabled
  coverage report: 56%, exceeding the repository's 25% floor.
- Three real Temporal workflow tests passed: same-path ordering, parallel paths
  within the same shared workflow, acceptance independent of processing,
  rollover/replay, and reconciliation while downstream work is blocked.
- Seven PostgreSQL/Temporal integration tests passed. They cover incremental
  chunk publication before parser completion, useful chunks surviving failure,
  generation fencing, deletion without resurrection, replacement cleanup,
  idempotent completion receipts, observation recovery and deletion gating.
- Consumer fault tests cover lost acceptance responses, lost observation commit
  responses, failed checkpoint persistence, out-of-order acknowledgements,
  cancellation, and record/byte bounds with slow submission or observation writes.
- Fresh Temporal 1.31.0 PostgreSQL schema setup, repeat schema setup, server
  startup with standalone activities enabled, and namespace creation passed in
  disposable containers. Indexing migrations through 015 passed in fresh test databases.
- The FastEmbed request schema accepted an unknown total chunk count using the
  deployed image's dependencies and the updated schema.

## Throughput measurement

**The real-native performance target is not verified.** The actual native scan
attempt failed with gRPC `UNAVAILABLE`: the gateway's upstream connection
terminated before response headers. No successful traversal/enqueue completion
was recorded for that attempt. No production indexing submissions were made.

The diagnostic synthetic gRPC fixture accepted and observed 10,000 records in
25.648 seconds: **389.89 files/second**. It used real Temporal acceptance and
PostgreSQL observation/checkpoint writes, with no processing activity workers.
This fixture does not measure native filesystem traversal and is not evidence
that the required end-to-end target has been met.

Configuration: Windows 11, AMD Ryzen 9 5950X (16 cores/32 threads), approximately
128 GiB host RAM; Docker Desktop with 32 CPUs and 62.8 GiB RAM. PostgreSQL 18.4,
pgvector image 0.8.5-pg18; Temporal CLI 1.8.3 / Server 1.31.2 using the disposable
in-memory dev server. One workflow worker, eight concurrent workflow tasks,
64 concurrent submissions, 64 shared workflows, 1,000 in-flight updates allowed
per workflow, 1,000-record / 4 MiB discovery buffer, and observation flushes every
100 records or 250 ms. Fixture document seeding was included in measured time.

## Operational limits

Text parsing publishes bounded chunks incrementally. Backends such as the current
Docling adapter expose a complete response, so their chunks become available only
when that backend returns. Successfully indexed chunks remain available on partial
failure; older chunks are removed only after successful replacement completion.

Standalone activities require Temporal Server 1.31+ and the enabled feature flag;
see [Temporal's standalone activity documentation](https://docs.temporal.io/activities/standalone-activity).
Existing unfinished legacy executions are unsupported.

## Deployment verification (2026-09-12 UTC)

Fixed the schema job's entrypoint override, which bypassed password loading,
and removed the renderer's obsolete Temporal CLI health-check override.
All 54 deployment tests passed. Schema creation and repeat execution passed
against password-authenticated PostgreSQL using the generated secret-loader
image and a mounted password file; the earlier trust-authentication test did
not cover this failure.

The running Swarm deployment then completed successfully: schema and namespace
setup passed, all 28 services passed readiness checks, and Native Agent health
and control RPCs passed for Console and indexer. Deployment took 207 seconds.
This deployment check does not establish the native streaming throughput target.
