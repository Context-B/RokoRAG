# WSLC PostgreSQL memory qualification

Setup budgets the WSL guest allocation in MiB. It subtracts the guest, service allowances and the operator's embedding budget once. The remainder is advisory. The operator can save a PostgreSQL allocation below the workload recommendation or above that remainder. PostgreSQL uses the saved container limit. FastEmbed shares the guest pool without a limit derived from its planning budget.

## Reserve used by Setup

| Component | Reserve in MiB |
| --- | ---: |
| Guest and kernel overhead | 1,024 |
| Base application services | 1,536 |
| Monitoring, when enabled | 1,536 |
| Each file pipeline | 64 |
| Each concurrent parse | 3,072 |
| First CPU embedding slot in each FastEmbed replica | 2,598 |
| Each additional CPU embedding slot in the same replica | 1,382 |
| Additional host RAM per GPU parse / GPU embedding slot | 256 / 128 |
| Additional RAM per parsing slot when audio is installed | 1,024 |

The embedding rows estimate headroom for each workload. The local embedding warning appears below the production recommendation of 2,048 MiB. The budget field defaults to 2,048 MiB on a fresh installation. For the small four-pipeline CPU profile at 12,288 MiB with monitoring enabled and audio disabled, the other allowances total 7,424 MiB. A 2,048 MiB embedding budget leaves 2,816 MiB for PostgreSQL; a 512 MiB budget leaves 4,352 MiB. The quarter-of-WSL recommendation in the latter case is 3,072 MiB. GPU and audio allowances remain estimates.

## FastEmbed concurrency qualification

On December 13, 2026, three fresh runs per configuration on `rr-wslc-1` exercised Snowflake Arctic Embed L with the installed CPU image, three WSL processors and 12,288 MiB of WSL RAM. Each request wave synchronized at inference and returned the expected 1,024-dimensional vectors. In all three two-replica runs the full-batch inference intervals overlapped. The installed workload was paused during part of the measurement series to isolate CPU contention. The guest minima below include its resident memory.

| Replicas × slots per replica | Cold load peak per replica (MiB) | Short batch peak (MiB) | Full batch peak (MiB) | Lowest guest MemAvailable (MiB) |
| --- | ---: | ---: | ---: | ---: |
| 1 × 1 | 1,656 | 1,675 | 1,982 | 5,241 |
| 1 × 2 | 2,547 | 2,566 | 3,035 | 5,124 |
| 1 × 4 | 1,761 | 1,815 | 2,977 | 4,610 |
| 2 × 1 | 1,513 | 1,531 | 1,839 | 3,688 |

Peaks are the largest sampled per-container working sets across repetitions (cgroup memory.current less inactive file pages). Cold load includes loading the model. The two-slot run had the highest cold-load footprint, so a single pair of runs would give an unreliable marginal estimate. For the base, use the largest one-slot peak, including the two-replica trials. For the shared-slot increment, take the larger of the two-slot increase over that base and one third of the four-slot increase. Multiply each result by the previous qualification margin of 2,048 / 1,562, using the measured bytes before rounding up to whole MiB. This yields 2,598 MiB per replica and 1,382 MiB per additional slot; these allowances cover every recorded peak. A different model, batch size or GPU can change the footprint.

## Measured CPU evaluation

On December 12, 2026, `rr-wslc-1` ran the small profile with three assigned CPUs, 10,496 MiB of WSL RAM and the Snowflake Arctic Embed L model. The installed release was 0.2.91. The qualification applied the proposed PostgreSQL settings to this installed stack and verified a live cgroup limit of 1,073,741,824 bytes and 256 MiB of shared buffers. Separate container tests exercised the candidate release's planner and startup script.

| Measurement | Result |
| --- | ---: |
| Highest sampled cold-start guest use (199 samples) | 3,559 MiB |
| Highest sampled guest use under load (155 samples) | 6,111 MiB |
| Lowest sampled guest MemAvailable under load | 4,089 MiB |
| Highest sampled container use, Docling / FastEmbed / PostgreSQL | 2,269 / 1,562 / 114 MiB |
| Work completed | 32 PDF pages, 36 embeddings inserted, 1,869 eight-neighbor searches |

The running container IDs, restart counters and OOM flags matched before and after the workload. Guest use is MemTotal minus MemAvailable. The sampling interval can miss short peaks. The PostgreSQL working set in this fixture was small relative to its 1 GiB limit. The embedding reserve includes room above the observed model footprint.

## Reproducing the checks

To qualify embedding concurrency, run `server/tests/benchmark_fastembed_memory.py` on stdin with the installed FastEmbed image as a disposable container. Mount the prepared model cache read-only, select CPU, and set `EMBEDDING_CONCURRENCY` to the slot count. For example, from a Docker shell with the script in the working directory:

```sh
image=$(docker inspect --format '{{.Image}}' rokorag-fastembed)
docker run --rm -i --network none --volumes-from rokorag-fastembed:ro \
  -e EMBEDDING_CONCURRENCY=2 --entrypoint python "$image" - < benchmark_fastembed_memory.py
```

Use fresh replicas for each of three runs at one, two and four slots. Repeat with two one-slot replicas started concurrently and verify overlapping inference intervals across them. The fixture synchronizes after admission and model-cache lookup, sends four short documents per request, then fills the default local batch of eight with 480-word texts. It checks every returned vector and reports sampled cgroup working-set peaks, guest memory minima and inference intervals. A larger configured batch or a different model requires separate qualification.

1. Run `dotnet run --project tests/windows-readiness -- --settings` from `server` on Windows to check the recommendation, advisory budgets, profile persistence and workload warnings.
2. On a disposable container host, set `RUN_POSTGRES_IMAGE_TEST=1` and run `pytest tests/test_wslc_postgres_memory.py`. The test starts the packaged PostgreSQL configuration at 884, 1,024, 2,048, 2,815 and 8,192 MiB, verifies the live settings and cgroup, builds a vector index, and checks data across container replacement.
3. For whole-stack qualification, use a disposable Windows installation with the Snowflake Arctic Embed L model prepared. Record its profile, active database settings and container restart counts. Start the stack cold at the candidate WSL allocation and verify the database cgroup and live settings. Sample guest MemAvailable and container memory during startup and load.
4. From PowerShell in `server`, run `Get-Content -Raw tests/benchmark_wslc_postgres_memory.py | wslc --session rokorag exec -i rokorag-rokorag /usr/local/bin/rokorag-secret-entrypoint python -`. The fixture parses two synthetic 16-page PDFs, embeds three batches of twelve texts and inserts the vectors into a temporary table while exercising a 5,000-row HNSW index. Check for successful completion, service restarts and OOM kills. Restore the original profile and verify readiness.

The workload exercises concurrent parsing, embedding, insertion and search on the internal service endpoints. Model choice, input complexity and concurrency affect peak memory. Repeat qualification when changing worker models, reserve allowances or the service mix.
