# RabbitMQ file-processing pipeline

> Historical design/validation record. Statements of proposed or then-current behavior
> below are not the current runtime contract. Use [runtime model retries](../../configure/models/model-sources.md) and [deployment settings](../../reference/settings.md).
> Use the current operator guides and release-specific acceptance evidence when assessing deployment readiness.

Status: implementation on `experiment/rabbitmq-pipeline`; see
[rabbitmq-validation.md](../validation/rabbitmq-validation.md) for measured validation and remaining limits.

## Current status - 2026-09-14

RabbitMQ is the implemented pipeline, not a pending experiment. Manual and
scheduled scans, independent parser/embedding replicas, GPU selection, cancellation,
retry policy and per-folder reporting are implemented. The original milestone
sequence and defaults below are historical planning context. Current settings
come from the deployer; native event ingestion remains future work. See
[architecture](../../develop/architecture.md) and [requirements](../requirements-traceability.md).
The original 10,000-file native acceptance and representative large-document
limits are still outstanding; later indexing benchmarks do not replace them.

## Objective

Durably queue millions of filenames while keeping the number of files and bytes
being processed small. A runner owns each file through parsing, embedding, and
saving. Slow downstream services stop admission through backpressure. Additional
stages can be added as ordinary runner steps.

Prefer a small implementation over a general workflow framework. Do not introduce
a PostgreSQL task scheduler, intermediate broker queues, replay compatibility,
or a cutover system preserving unfinished Temporal executions.

## Agreed architecture

```text
directory scan / file-event producer
                 |
        confirmed RabbitMQ publish
                 |
    fixed queues selected by file-path hash
                 |
     one active consumer per queue
     prefetch 1, manual acknowledgement
                 |
          file pipeline runner
                 |
      parse -> bounded chunks -> embed -> save
                 |
       record terminal result -> acknowledge
```

- RabbitMQ is the durable task backlog. It carries small file instructions, not
  file bodies, parsed documents, or embedding vectors.
- Each queue has one active consumer. Its runner processes one file at a time;
  separate queues provide file-level parallelism. Standby consumers may take
  over after a connection failure.
- The runner defines the sequence and handles stage results and failures. No
  Temporal workflow, activity, dispatcher, or replacement workflow engine is
  needed.
- Parsing and embedding services retain independently limited worker capacity.
  The runner calls those services and saves results. There are no ephemeral
  RabbitMQ queues between stages.
- PostgreSQL stores the final index, scan observations/checkpoints, and result
  accounting. These records describe work; they do not assign or schedule it.

## Routing and ordering

- Route by a stable hash of source identity and the canonical full file path.
  Do not use the basename or Python's process-randomized `hash()`.
- Use one shared routing function for discoveries, updates, and deletes. Preserve
  source-specific path case semantics and normalization.
- Keep the number of queues and the routing algorithm fixed while work is
  outstanding. Adding runners does not change the routing rule. Changing the
  queue count requires an explicitly stopped and emptied development backlog.
- Queue order is arrival order, not necessarily the real-world chronological
  order of events from multiple producers. Preserve stable message IDs and
  available source versions to detect replay or stale requests.
- Retry the current request without advancing that queue. A slow file therefore
  delays other files hashed to that queue; other queues can continue.
- Do not assume single-active-consumer delivery prevents all overlapping side
  effects after a connection failure. Retain generation/version checks so a late
  attempt cannot overwrite a newer generation or recreate a deleted document.

## Intermediate data and backpressure

- Plain text remains an incremental read path. Apply explicit chunk-size limits
  and a total byte limit to buffered text and vectors.
- Small intermediate products can remain in memory. A crash may repeat parsing
  or embedding; duplicate-safe saves make that acceptable.
- Large Docling results may use temporary disk artifacts for the current file.
  Prefer native chunk JSONL where the installed version supports it, read a
  bounded number of records at a time, and avoid loading the complete result.
- JSONL export alone does not guarantee streaming conversion or bounded Docling
  RAM. Validate the deployed Docling API, export behavior, and internal memory
  controls before choosing the adapter implementation.
- Enforce one active conversion per Docling instance initially. One container
  replica does not enforce that limit. Reject or defer excess requests rather
  than accumulate uploaded documents inside Docling.
- Temporary artifacts belong to an active task and are cleaned after success,
  terminal failure, cancellation, and abandoned attempts. Limit their total disk
  footprint; do not pre-parse the waiting backlog.
- Container-local artifacts need not survive container replacement. The original
  unacknowledged file task is the durable recovery unit. Transfer artifact data
  through a service interface; a local container path is not a shared reference.
- Docling service errors or full chunk buffers stop upstream work. Keep broker
  heartbeats responsive while parsing, embedding, or waiting on a service.
- Save useful chunks incrementally. Do not require a complete document to finish
  before saving its first chunks. Successful replacement completion may remove
  superseded chunks; partial failure must preserve useful indexed data.

## Delivery, retry, and terminal results

- Use durable queues, persistent messages, publisher confirmations, and mandatory
  routing. Treat returned/unroutable publications as failures.
- Use stable task IDs across ambiguous publication retries. Producer confirmation
  is durable acceptance, not processing completion.
- Acknowledge a task only after its final database result and completion receipt
  have committed. A crash after commit but before acknowledgement must not repeat
  counters or damage saved data.
- Keep the existing uniquely keyed result-receipt approach where applicable.
  Record a terminal receipt and increment job counters in one transaction.
- For downstream outages or overload, retry with capped exponential backoff and
  jitter. Do not turn valid files into permanent failures merely because a
  dependency stayed unavailable through a fixed attempt count.
- Invalid requests and permanent parsing failures produce a recorded terminal
  failure, including partial progress where present, and then acknowledge.
- Configure acknowledgement timeouts for the supported task duration. A connection
  failure or acknowledgement timeout can cause redelivery; correctness must not
  depend on an attempt running exactly once.
- Define broker delivery-limit behavior explicitly so repeated worker failures
  cannot silently discard tasks. Any exhausted broker deliveries go to a durable
  failure queue with monitoring. This is a terminal safety mechanism, not a set
  of inter-stage or delayed retry queues.
- Cancellation stops further work for the cancelled job and records a terminal
  outcome. Queued tasks check cancellation before expensive processing; active
  tasks check between chunks and service calls. Fence late writes.

## Scans, completion, and reporting

- Keep the native recursive streaming scan. Publish discoveries concurrently with
  bounded buffering; do not accumulate the full inventory.
- Persist observations independently of publication. Advance the contiguous scan
  checkpoint only when both observation and confirmed publication have succeeded.
- Preserve explicit traversal completion separately from publication/drain
  completion. Reconcile deletions only after successful traversal, confirmed
  publication of all discoveries, and committed observations.
- Start deletion reconciliation without waiting for parsing, embedding, or saving.
  Publish deletes through the same path-hashed file-task interface.
- Replace coarse Temporal scan recovery with a durable scan-request queue and a
  scan consumer using the existing checkpoint. It acknowledges only after scan
  publication and deletion reconciliation finish. It does not wait for file
  processing, and it does not use PostgreSQL as a retry queue.
- Interrupted, failed, or cancelled traversal cannot authorize deletion
  reconciliation. Checkpoint replay may publish duplicates but must lose no files
  or double-count terminal results.
- Report RabbitMQ ready and unacknowledged task counts, message-body bytes,
  publish/acknowledgement rates, and failures. These bytes measure task payloads,
  not the source files referenced by them.
- Retain application reporting for traversal, enqueue completion, active stage,
  successful/partial/failed files, and overall scan-job completion. Aggregate
  broker metrics are not per-job completion accounting.

## Original proposed defaults (historical)

These are starting choices for validation, not measured performance guarantees.

| Setting | Initial choice |
| --- | --- |
| Experimental branch | `experiment/rabbitmq-pipeline` |
| First milestone scope | Manual directory scans; native event ingestion disabled |
| File queues | 4 fixed queues, one runner per queue |
| File prefetch | 1 per consumer |
| Active Docling conversions | 1 per Docling instance |
| Initial embedding concurrency | 1 request per embedding service instance |
| Buffered chunk payload | At most 4 MiB per runner, including text and vector payloads |
| Scan submission concurrency | Retain 64, subject to broker measurements |
| Buffered discoveries | Retain 1,000 records or 4 MiB, whichever is reached first |
| Retry delay | Exponential backoff from 2 seconds, capped at 60 seconds, with jitter |
| Development broker | One RabbitMQ node with a persistent data volume |

Use quorum queues with the single-active-consumer option for file tasks. One
development broker provides persistence across process restarts, not tolerance
of losing its storage. Validate acknowledgement timeout and delivery-limit
settings against the pinned RabbitMQ release. Record these settings in the
installer's validated configuration rather than relying on implicit defaults.

## Original implementation sequence (historical)

Complete and review each step before broadening the experiment.

1. **Create the branch.** Preserve all current working-tree changes and removals.
   Do not restore legacy code or silently reset existing work.
2. **Prove queue behavior in isolation.** Add RabbitMQ provisioning and a minimal
   producer/consumer test. Verify confirmations, routing, prefetch, restart
   redelivery, queue metrics, and backlog capacity before integrating parsers.
3. **Implement one file runner.** Extract reusable parsing, embedding, and saving
   functions from Temporal decorators. Prove plain-text processing, bounded
   memory, retries, idempotent saves, partial results, and terminal acknowledgement.
4. **Validate Docling.** Inspect the installed package and API rather than assuming
   upstream features exist. Exercise one large document, measure peak RAM and
   disk, select the artifact/export adapter, and document supported size limits.
5. **Connect manual scans.** Replace Temporal submission with confirmed publication,
   retain observation/checkpoint guarantees, and connect completion reporting and
   deletion reconciliation. Validate multiple file queues and bounded admission.
6. **Remove Temporal on the branch.** Remove SDK dependencies, workflow/activity
   code, worker services, schema/namespace jobs, configuration, UI links, and
   obsolete tests. Update installer ordering to provision RabbitMQ before its
   producers and runners. Remove obsolete deployed services explicitly; do not
   blindly prune services during partial stack deployment.
7. **Consider native events separately.** After directory indexing works, route
   ordinary native updates/deletes through the same task interface. Design
   uncertainty/reconciliation recovery separately; do not revive the deleted
   full-inventory producer or silently ignore uncertainty in an enabled event mode.

No deployment reset, deletion of existing index data, or broker installation is
authorized merely by the creation of this document. During implementation,
announce any required development execution cleanup explicitly; do not build
compatibility machinery for it.

## Acceptance tests

- Queue one million small filename tasks with consumers stopped. Record publish
  throughput, broker RAM/disk, confirmation latency, and queue counts; restart the
  broker and verify the confirmed backlog survives.
- Stop embedding while runners are active. Verify file admission, chunk memory,
  and temporary artifacts remain bounded; scan enqueueing continues until broker
  capacity is reached. Resume embedding and verify forward progress.
- Kill a runner during parsing, after embedding, after saving a chunk, and after
  committing its terminal receipt but before acknowledgement. Verify no lost
  tasks, stale writes, duplicate chunks, or duplicate completion counts.
- Send update/delete requests for the same canonical path and work for different
  queues. Verify serialization, parallelism, retry blocking, and failover behavior.
- Test source disappearance, cancellation, parser partial failure, unsupported
  formats, service timeouts, and container-local artifact loss.
- Inject scan failures after publication, after observation commit, and before
  checkpoint persistence. Verify recovery and the deletion-reconciliation gate.
- Test large text and representative large PDFs separately. Report Docling peak
  conversion memory independently of runner buffer usage and JSONL read memory.
- Measure native traversal, RabbitMQ confirmations, and PostgreSQL observations
  together over 10,000 small files. Retain the original target of at least 200
  files/second for discovery and enqueueing, with hardware and service settings
  reported. Synthetic publication alone does not satisfy this measurement.

## Reference material

- [RabbitMQ acknowledgements and publisher confirmations](https://www.rabbitmq.com/docs/confirms)
- [RabbitMQ consumers and single active consumer](https://www.rabbitmq.com/docs/consumers)
- [RabbitMQ quorum queues](https://www.rabbitmq.com/docs/quorum-queues)
- [RabbitMQ queue monitoring](https://www.rabbitmq.com/docs/monitoring)
- [Docling pipeline options](https://docling-project.github.io/docling/reference/pipeline_options/)
- [Docling supported export formats](https://docling-project.github.io/docling/usage/supported_formats/)

Upstream documentation can differ from installed versions. Version-specific
behavior must be verified during the isolated broker and Docling milestones.
