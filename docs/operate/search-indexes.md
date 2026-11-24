# Database search indexes

RokoRAG automatically builds PostgreSQL search indexes after deployment. Existing
documents and vectors are reused. This does not trigger parsing, embedding, or a
new document-index version. Native does not need an update for this feature.

## Watch a build

Open **Console > Indexing > Database search indexes**. Each index shows its purpose,
model/version where applicable, state, size, start time, elapsed build time and
PostgreSQL's current build phase. A percentage is shown only when PostgreSQL reports
a block total. It describes that phase, not the whole operation.

The scan worker builds one index at a time under a database advisory lock. Active
search comes first, followed by metadata lookups, a building model version, and a
retained prior version. Builds use `CREATE INDEX CONCURRENTLY`, so normal writes
and searches continue. Until a valid index is ready, searches use exact comparison.
Concurrent creation still consumes CPU, disk bandwidth and additional disk space,
and can wait for other transactions.

Builds use 64 MiB of maintenance memory and no parallel maintenance workers. This
limits build memory but is not a container memory limit. A large HNSW build can
take considerably longer when its graph exceeds that memory budget. Allow room
for the completed indexes and temporary build work; there is no universal size
ratio. PostgreSQL's ordinary query-memory settings are not changed by this feature.

Interrupted invalid builds are removed and rebuilt. Brief lock contention is
retried automatically. Disk exhaustion and other errors appear on this page;
correct the reported problem and select **Retry**. A valid index with an unexpected
definition requires administrator review. RokoRAG does not adopt or overwrite an
unrelated index that happens to use the same name.

## Search behavior

Each embedding version has its own partial HNSW cosine index, restricted to the
version, embedding space and dimension count:

| Embedding dimensions | Acceleration |
| --- | --- |
| Up to 2,000 | Full-precision vector HNSW |
| 2,001 to 4,000 | Half-precision HNSW expression |
| Above 4,000 | Exact search |

Original vectors remain unchanged. Candidates are ranked using those original
vectors before results are returned. HNSW uses `m=16`, `ef_construction=64`,
`ef_search=200`, strict iterative scanning and a 20,000-tuple scan limit. It is
approximate: it can miss a closer result. **Use exact k-NN search** is an administrator
diagnostic override, saved with **Save search mode**.

Both paths filter to the current document generation, active folders and nonempty
text. Native authorization remains mandatory for every returned document. If the
approximate candidates do not supply enough authorized, distinct results, one
exact query runs using the same embedding and database snapshot. Each path retains
the existing 1,000-candidate authorization budget; fallback does not guarantee a
full result set. Query timeouts are reported as failures rather than triggering a
second expensive scan. The session is revalidated before returning results.

Metadata indexes accelerate reverse document membership, document/generation chunk
lookup, case-insensitive filename substring matching and path-prefix matching.
Existing primary keys already index document IDs; they are not duplicated. Short
or unselective filename searches may still legitimately use sequential scans.

Normal full rebuilds do not create another embedding version just for these indexes.
During a model change, the existing active/building/prior lifecycle still applies.
When an embedding version is deleted, the worker removes its managed HNSW index.
Administrator-created indexes are left alone.

## Measure where time goes

The Indexing page shows median and p95 timings for query embedding, database
candidate retrieval, Native authorization and the total request. It also shows
the latest request IDs, execution mode, fallback reason and success/failure.
Timing storage contains no query text, paths, document contents, tokens or SIDs.
Existing opt-in development search tracing is separate and can contain content.

At most 1,000 timing samples are retained for 24 hours. A bounded asynchronous
queue drops samples if diagnostics cannot keep up. Failed diagnostic writes never
fail a search. Percentiles summarize successful recorded requests, not every
request, and total time includes overhead not assigned to the individual stages.

For settings, relation sizes and exact/HNSW query plans, run the included script
inside a running application container on the Docker host:

```sh
docker ps --filter label=com.docker.swarm.service.name=rokorag_rokorag
docker exec <container-id> /app/.venv/bin/python /app/scripts/search_index_diagnostics.py
```

Use the appropriate stack name if it is not `rokorag`. Add `--analyze` to execute
the representative queries and collect actual plans and buffer counts. These are
read-only queries with a 15-second statement limit, but they do consume resources.
The script uses a stored sample vector and omits that vector from its output. It
does not call an embedding provider or return document contents. Running it from
source requires `DATABASE_URL` in the environment and the server Python environment.

## Validation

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
