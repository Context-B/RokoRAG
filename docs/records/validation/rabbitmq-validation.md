# RabbitMQ pipeline validation

> Historical design/validation record. Statements of proposed or then-current behavior
> below are not the current runtime contract. Use [installer acceptance](../../develop/acceptance-scenarios.md).
> Use the current operator guides and release-specific acceptance evidence when assessing deployment readiness.

Branch: `experiment/rabbitmq-pipeline`. Measurements taken September 11, 2026
local time (September 12 UTC). Implementation and isolated tests are complete;
the 10,000-file native throughput acceptance test remains outstanding.
That statement describes the measurement date: subsequent development deployed
the RabbitMQ pipeline and added GPU execution, replicas, schedules, retries and
Console changes. The measurements below have not been rerun for this review.

## Environment

- Windows 11 build 26100; AMD Ryzen 9 5950X, 16 cores / 32 logical processors.
- Docker Desktop Linux engine 29.6.1, 32 CPUs, 62.76 GiB available to Docker.
- RabbitMQ 4.2 management image, one node, durable quorum queues, persistent
  messages, publisher confirmations and mandatory routing. A single-node quorum
  queue provides restart durability, not protection against loss of its disk.
- PostgreSQL: `pgvector/pgvector:0.8.5-pg18`, isolated databases on port 5549.
- Python 3.13, aio-pika 9.6.2, aiormq 6.9.4, ijson 3.5.1.
- Docling Serve 1.26.0, docling-slim 2.107.0, CPU inference, one admitted conversion.
- Existing application services also ran on this Docker host during measurements.

## Measured results

| Check | Result |
|---|---|
| Broker backlog with consumers stopped | 1,000,000 confirmed filename messages in 286.095 seconds: **3,495/sec**. Four queues, 512 outstanding publications in this broker-only benchmark. |
| Restart durability | All 1,000,000 messages survived container restart: queue counts 250,070; 249,888; 249,736; 250,306. |
| Broker memory | Docker reported 611.6 MiB before restart. |
| Broker disk | 390 MiB under the broker data directory after backlog and native scan tests; includes broker metadata and test traffic. |
| Native traversal + confirmed publication + PostgreSQL observations | **2,247 files in 3.525 seconds: 637.49/sec**, 64 concurrent submissions, no processing workers. This is a real native stream, not the synthetic fixture. |
| Plain-text reader | 1 GiB input, 131,072 chunks of at most 8,192 characters, 2.137 seconds, 2,467,578 bytes peak traced Python allocations. This measures the reader, not embedding/indexing throughput or whole-process RSS. |
| Docling text PDF | 100 pages / 323,707 input bytes, 217 chunks, 259,424 characters, 96.486 seconds. Peak sampled container memory 3,169,312,768 bytes; OCR disabled. This is not a representative large scanned PDF or a 1 GiB PDF. |
| Container smoke test | A real runner container consumed a RabbitMQ deletion, committed the PostgreSQL result receipt, and acknowledged it; queue returned to zero. |

The broker-only result does **not** satisfy the native 10,000-file target. The
configured native scope supplied only 2,247 files. A controlled source with at
least 10,000 small files is still needed for sustained throughput acceptance.
No parsing, embedding, or indexing workers participated in the native enqueue
measurement; their absence did not prevent discovery completion.

Raw measurement output is retained locally in `.local/rabbitmq-*.json` and
`.local/rabbitmq-*.log`. Benchmark drivers are `tests/benchmark_direct_scan.py`
and `tests/benchmark_rabbitmq_backlog.py`. The backlog benchmark purges its
selected file queues and requires explicit disposable-broker configuration.

## Correctness checks

The complete unittest run finished with **359 passed and 5 skipped** (364 total).
It includes live isolated PostgreSQL and RabbitMQ tests.
It covers:

- Mandatory publication, prefetch-one backpressure, single-active-consumer
  failover, and redelivery before acknowledging the next task.
- Partial parser failure and interruption retaining saved chunks; retry after
  saving but before the receipt; receipt replay suppressing repeated stages.
- Update/delete replay not resurrecting a document, same-path exclusion, and
  progress on other paths while embedding is blocked.
- Inline overload retries and chunk/vector buffer limits.
- Independent observation writes, contiguous checkpoints, lost publication or
  commit responses, cancellation, and bounded discovery buffers under slow
  confirmation/database writes.
- Reconciliation blocked by interrupted/cancelled discovery; early completion
  receipts cannot finish the job before consumer drain and reconciliation.
- Docling admission rejecting excess work before reading the upload, parser
  response disk limits, and oversized JSON scalar rejection.
- Installer configuration, removal of obsolete services, and all indexing schema
  migrations through 016 on a disposable database.

Both worker and Docling images build. The rebuilt Docling synchronous chunk API
converted HTML successfully. The actual saved installer configuration passes
`scripts/deploy.py plan` and Docker's full stack configuration validation.

## Implementation limits and follow-up validation

- Native events remain disabled. This branch implements manual directory scans;
  source event version/ordering and uncertainty recovery are separate work.
- A completed synchronous Docling response is temporarily spooled to local disk
  and decoded incrementally. It is JSON, not JSONL. There is no intermediate
  broker queue or database task scheduler.
- Docling's own RAM is not bounded by the runner's byte limit. Representative
  large scanned PDFs, OCR, peak temporary disk, and a container-kill test during
  an actual large conversion still need measurement before declaring a supported
  maximum document size.
- PostgreSQL session advisory locks exclude overlapping attempts for a path
  after broker disconnection. Index and receipt writes share that session;
  PostgreSQL does not assign tasks or store a pending execution backlog.
- Fixed queue count is an operating constraint: stop and empty the development
  backlog before changing it. Retries deliberately block that queue.
- The installer removes obsolete services and stops changed consumers before
  schema changes. Previous unfinished engine executions are not imported. Start
  a new manual index job after installing this development branch. Deployment
  ordering is tested; the existing application installation had not yet been replaced at that measurement date.
- Runtime code under app/shared/console/fastembed is approximately **900 lines
  smaller**, including new files and excluding documentation, tests, and lockfile
  changes. Historical SQL migrations remain; execution/replay compatibility does not.
