# PostgreSQL integration tests

Run from `server` with Python 3.13, the frozen `test` and `mcp-service` extras,
and a running Docker engine capable of Linux containers:

```powershell
uv sync --frozen --extra test --extra mcp-service
uv run --frozen --extra test --extra mcp-service python scripts/test_postgres.py
```

The same command works on Linux. When using an IDE-managed interpreter, invoke
`scripts/test_postgres.py` with that interpreter. The runner uses its own Python
executable for collection and every pytest subprocess.

The runner reads the digest-pinned PostgreSQL/pgvector image from the deployment
Compose file. Docker pulls it if necessary. No existing RokoRAG deployment,
production credentials, or RabbitMQ instance is needed.

## Isolation and execution

Each invocation owns a uniquely named container, generated credentials, a random
localhost port, and disposable storage. It overrides all six test database URLs
and application database URLs in child processes without changing the parent
environment or saved configuration. Existing databases are never accepted as a
target. Fixtures intentionally drop schemas, so do not manually point these tests
at an existing installation.

The runner recreates all test databases between modules, using the exact names or
prefixes enforced by their guards. Fixtures apply their own migrations. The 107
PostgreSQL tests are selected by the `postgres` marker across 17 registered
modules, including collections and search flexibility tests that import database
fixtures from other modules. Mark new database-backed tests and register any new
module in `scripts/test_postgres.py`; collection fails on registry mismatches.

Tests run sequentially without an early failure cutoff. Failed modules do not
prevent subsequent modules from running. A selected-test skip, empty selection,
collection error, count mismatch, or cleanup failure makes the run fail. Readiness
is bounded to 90 seconds, each test module to 180 seconds, and the run to 15
minutes. Container cleanup runs after success, failure, and keyboard interruption.
A forcibly killed process or stopped Docker daemon may prevent automatic cleanup;
the diagnostic identifies the uniquely named owned container.

## Reports and troubleshooting

Reports default to a unique directory beneath `server/.local/postgres-tests`.
Use `--output <directory>` to select a destination. Outputs include collection logs,
per-module logs and JUnit XML, PostgreSQL logs, and `summary.json`. Generated
passwords are redacted. Use a new output directory for each run to retain history.

- Docker unavailable: start the engine and verify `docker version` succeeds.
- Image/startup failure: inspect `postgres.log` and the summary; verify the pinned
  image can be pulled and Docker has adequate resources.
- SQL/test failure: inspect that module's log and JUnit report. Check fixture
  migrations and current service contracts before changing assertions.
- Selection mismatch: ensure every marked module appears in the registry and
  every registered module contains selected tests.
- Cleanup failure: remove only the exact `rokorag-postgres-test-<id>` container
  named in the diagnostic, including its anonymous volume (`docker rm -f -v`).

CI runs this command in a separate `postgres-integration` job and uploads results
on success or failure. The ordinary unit job retains its coverage threshold.
These tests do not replace Native, RabbitMQ, identity-provider, or live chat-client
acceptance testing.

## Search acceleration tests

`tests/test_search_acceleration.py` uses a disposable PostgreSQL database whose
name starts with `rokorag_pipeline_test_`, supplied by `PIPELINE_TEST_DATABASE_URL`.
It resets the indexing and crawl schemas. Never point it at an application database.

The 12,000-vector, 64-dimension fixture achieved about 99% mean recall@10 against
exact search. A local run measured database p95 around 66 ms exact and 25 ms HNSW.
Those are fixture results, not a customer performance guarantee. Acceptance on
the deployed corpus should compare exact and accelerated results and timings,
aiming for at least 95% recall@10 and twice the database speed, while checking
authorization and total latency. Disk speed, dimensions, permissions, cache warmth
and query distribution all affect the outcome.

Running `scripts/search_index_diagnostics.py` from source, rather than in a
deployed container, requires `DATABASE_URL` in the environment and the server
Python environment. See [Database search indexes](../operate/search-indexes.md)
for the behaviour under test.
