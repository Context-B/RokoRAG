<!-- doc: id=operate.search-indexes; audience=administrator; applies_to=Linux host, Console; reviewed=2026-11-26 -->
# Database search indexes

RokoRAG builds PostgreSQL indexes that make search and file lookups faster. It
builds them automatically after setup and updates, using the documents and
embeddings already stored: nothing is parsed or embedded again. Search keeps
working while they build, using slower exact comparison until each index is
ready.

## Which task do I need?

<!-- assistant: ask what the user sees. An index that is still building is normal; only a failed state needs action. The exact search override is a diagnostic: suggest turning it off again afterwards. -->

| What happened | Task |
| --- | --- |
| You want to know whether indexes are ready | [Check index builds](#check-index-builds) |
| An index shows `failed` | [Fix a failed build](#fix-a-failed-build) |
| Search feels slow | [Find where search time goes](#find-where-search-time-goes) |
| You suspect search is missing results | [Compare with exact search](#compare-with-exact-search) |

## Check index builds

1. **Console:** open **Indexing**.
2. Find **Database search indexes**.
   - You should see: one row for each index, with its purpose and model, state,
     size and build progress.
   - If you see "Waiting for the scan worker to schedule database indexes":
     builds have not started yet. Wait a few minutes; the page refreshes itself.

**Checkpoint:** each index shows `ready`, or `exact-search-only` for models whose
embeddings are too large to index (see [How search uses the indexes](#how-search-uses-the-indexes)).

Indexes build one at a time, the one used by current searches first. Build
progress shows PostgreSQL's current phase; a percentage, when shown, is for that
phase only. Large libraries can take a long time.

## Fix a failed build

1. **Console:** on **Indexing > Database search indexes**, read the message on
   the failed row.
2. Correct the problem it reports. The most common is a full disk on the Linux
   host: free space or add storage.
3. Select **Retry** on that row.

**Checkpoint:** the row changes to building, and later to `ready`.

Search keeps working with exact comparison while an index is missing.

- If a row says "Index unavailable; exact search is in use" while its state is
  `ready`: the index exists but has an unexpected definition, for example
  because someone created an index with the same name by hand. An administrator
  must review it in PostgreSQL. RokoRAG will not overwrite an index it did not
  create.

## Find where search time goes

1. **Console:** on **Indexing > Database search indexes**, find **Recent search
   timings**.
   - You should see: median and p95 times for **Query embedding**, **Database
     candidate search**, **Native authorization** and **Total**.
2. Compare the stages:
   - **Query embedding** high: the embedding model or its provider is slow.
   - **Database candidate search** high: check that indexes are `ready`, and
     that the Linux host has enough memory and disk speed.
   - **Native authorization** high: Native is slow checking file permissions.
     Check the load on the Windows Native host and the responsiveness of the
     watched folders' storage.
3. Open **Latest requests** to see whether recent searches used the index or fell
   back to exact search, and why.

**Checkpoint:** you know which stage takes the time.

Up to 1,000 searches from the last 24 hours are kept. No query text, document
content, paths or credentials are recorded. Total time includes overhead not
assigned to a stage.

For PostgreSQL settings, index sizes and query plans, run the diagnostic script
on the Linux host:

```sh
sudo docker ps --filter label=com.docker.swarm.service.name=rokorag_rokorag
sudo docker exec <container-id> /app/.venv/bin/python /app/scripts/search_index_diagnostics.py
```

Add `--analyze` to run sample queries and show actual plans. The queries are
read-only and limited to 15 seconds each, but they use resources. The output
contains no document content.

## Compare with exact search

Indexed search is approximate and can occasionally miss a closer result. To check:

1. **Console:** on **Indexing > Database search indexes**, select **Use exact k-NN
   search (diagnostic override)**, then **Save search mode**.
2. Repeat the search in your chat client and compare the results.
3. Clear the box and select **Save search mode** again.

**Checkpoint:** the override is off again. Exact search is slower for everyone
while it is on.

## How search uses the indexes

Each embedding version gets its own index, chosen by the number of dimensions the
embedding model produces:

| Embedding dimensions | Acceleration |
| --- | --- |
| Up to 2,000 | Full-precision vector index (HNSW) |
| 2,001 to 4,000 | Half-precision vector index |
| Above 4,000 | None: exact search |

Stored embeddings are never changed. Candidates found through the index are
re-ranked using the original embeddings. If the index does not supply enough
results the user is allowed to see, one exact search runs instead. Native checks
file permissions for every result either way, with the same limit of 1,000
candidates, so a search can still return fewer results than asked for. A query
that times out is reported as a failure rather than retried.

Other indexes speed up looking up a document's folders and chunks, filename
searches and path-prefix searches. Very short or common filename searches may
still scan the table.

When you change the embedding model, the new version gets its own index while the
old one keeps serving searches. Deleting an embedding version removes its index.
Indexes created by administrators are left alone.

### Technical details

- Builds use `CREATE INDEX CONCURRENTLY` under a database advisory lock, so
  writes and searches continue. They still use CPU, disk bandwidth and extra disk
  space, and can wait for other transactions.
- Builds use 64 MiB of maintenance memory and no parallel workers. This is not a
  container memory limit. A large HNSW build takes longer when its graph exceeds
  that budget. PostgreSQL's ordinary query memory settings are unchanged.
- Interrupted builds are removed and rebuilt; brief lock contention is retried.
- HNSW uses cosine distance with `m=16`, `ef_construction=64`, `ef_search=200`,
  strict iterative scanning and a 20,000-tuple scan limit. Each index is partial:
  limited to one version, embedding space and dimension count.
- Both paths filter to the current document generation, active folders and
  non-empty text, and revalidate the session before returning results.
- Timing samples go through a bounded queue that drops samples under load; a
  failed diagnostic write never fails a search. Opt-in development search tracing
  is separate and can contain content.

Test-fixture results and acceptance targets are in
[PostgreSQL integration tests](../develop/postgres-testing.md#search-acceleration-tests).
