# Test Strategy

Tests are delivered in three layers. A requirement must have evidence in the
appropriate layer before its traceability status moves to `Implemented`.

## Unit tests

The current `tests/test_*.py` suite runs without external services. It covers
pure behavior and service boundaries with controlled fakes or mocks. CI runs
this layer on every push and pull request with branch coverage.

Run it locally with:

```powershell
uv run --extra test --extra mcp-service coverage run -m unittest discover -v
uv run --extra test --extra mcp-service coverage report
```

The initial coverage floor is 25 percent, based on the 2026-08-20 measured
baseline of 26 percent. Raise the floor as each finding adds verified behavior;
do not lower it to accommodate untested code.

The pipeline tests cover coarse scan recovery, RabbitMQ delivery ordering,
incremental chunk saves, cancellation, bounded discovery buffering, and stable
receipt identities. Legacy dispatcher and replay-compatibility tests are removed.

## Integration tests

Integration tests will exercise real service boundaries such as PostgreSQL and
pgvector migrations, RabbitMQ delivery and runner execution, Docling conversion, BiFrost,
and FastEmbed. They must isolate their database state and use explicit test
fixtures. Coverage beyond the PostgreSQL scan tests below remains part of FIND-006.

`test_bulk_stream_postgres.py` now exercises streamed scan observations,
interrupted traversal, retry-safe aggregate counts, and bounded diagnostics
against PostgreSQL. Set `BULK_STREAM_TEST_DATABASE_URL` to an empty disposable
database whose name begins with `rokorag_bulk_stream_test_`, then run
`uv run python -m unittest tests.test_bulk_stream_postgres`. The test applies
the relevant indexing migrations there; remove the disposable database after
the run. Without that variable these integration tests are skipped.

`tests.test_corpus_reconciliation` covers the current shared Sync/full-rebuild
inventory, new-file discovery, deletion before publication, incomplete scans,
source/configuration changes, cancellation, and idempotent publication. Run with
`INDEX_VERSION_TEST_DATABASE_URL` pointing at the disposable `rokorag_index_test`
database. This suite recreates its schemas and must never target an installation.

The older `tests.test_direct_scan_consumer` benchmark helper covers record/byte backpressure, independent
observation writes, checkpoint gaps, lost acceptance/commit responses and cancellation.

Run `uv run python -m tests.benchmark_direct_scan --native-container NAME --files 10000`
with an isolated `RABBITMQ_URL` and `BULK_STREAM_TEST_DATABASE_URL` pointing at a migrated disposable database
(with the complete indexing schema). The named application container supplies
read-only native traversal; submissions and observations go to isolated services.
The native stream must finish explicitly; truncating a sample cannot mark success.
Use `--synthetic-native` only for diagnostics, never to claim the real-source target.
See [the measured pipeline report](../../docs/records/validation/rabbitmq-validation.md) for hardware,
configuration, results and the current native-service limitation.

## End-to-end tests

The historical FIND-004 acceptance suite expected a development crawl bind
mount. That mount has been removed from the application deployment. The suite
must be converted to use an isolated Native Agent-backed test source before it
is run again.

The application deployment no longer supplies a host-directory bind mount.
Filesystem acceptance tests therefore require an isolated test fixture or a
Native Agent-backed test source; do not attach an arbitrary host directory to
the application or worker containers.

The older native event and move acceptance scenarios must be revised before
that producer is re-enabled. They are not evidence for this manual-scan pipeline.

### RabbitMQ runner integration

Set `PIPELINE_TEST_DATABASE_URL` to a disposable database named
`rokorag_pipeline_test_*`, and `RABBITMQ_TEST_URL` to an isolated `pipeline-test`
vhost. `test_rabbitmq_pipeline.py` resets that test database's indexing/crawl
schemas and purges its test queue. It tests partial saves, receipt replay,
same-file exclusion, cross-file concurrency, service retries, prefetch, and
broker redelivery. Never point these tests at application data.

Measured results and remaining acceptance checks are in
[the RabbitMQ validation report](../../docs/records/validation/rabbitmq-validation.md).
