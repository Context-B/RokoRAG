# WSLC PostgreSQL memory qualification

Setup uses the WSL guest allocation as its starting point. Windows host RAM and GPU VRAM do not count toward the database budget. Setup subtracts the service reserve in MiB and rounds the remainder down to whole GiB. The recommended budget is one quarter of WSL RAM rounded down, bounded by the resulting range.

## Reserve used by Setup

| Component | Reserve in MiB |
| --- | ---: |
| Guest and kernel overhead | 1,024 |
| Base application services | 1,536 |
| Monitoring, when enabled | 1,536 |
| Each file pipeline | 64 |
| Each concurrent parse | 3,072 |
| Each concurrent embedding request | 2,048 |
| Additional host RAM per GPU parse / GPU embedding slot | 256 / 128 |
| Additional RAM per parsing slot when audio is installed | 1,024 |

The four-pipeline CPU profile with monitoring, one parser, one embedding slot and no audio reserves 9,472 MiB. It needs 10,496 MiB of WSL RAM to offer a 1 GiB evaluation budget and 11,520 MiB to offer 2 GiB. At 12 GiB of WSL RAM its recommended and maximum PostgreSQL budgets are both 2 GiB. Setup applies the evaluation exception only to this service mix. Allowances for GPU, audio and additional worker slots are planning estimates.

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

1. Run `dotnet run --project tests/windows-readiness -- --settings` from `server` on Windows to check the recommendation, hard limits, profile persistence and evaluation warning.
2. On a disposable container host, set `RUN_POSTGRES_IMAGE_TEST=1` and run `pytest tests/test_wslc_postgres_memory.py`. The test starts the packaged PostgreSQL configuration at 1, 2 and 8 GiB, verifies the live settings and cgroup, builds a vector index, and checks data across container replacement.
3. For whole-stack qualification, use a disposable Windows installation with the Snowflake Arctic Embed L model prepared. Record its profile, active database settings and container restart counts. Start the stack cold at the candidate WSL allocation and verify the database cgroup and live settings. Sample guest MemAvailable and container memory during startup and load.
4. From PowerShell in `server`, run `Get-Content -Raw tests/benchmark_wslc_postgres_memory.py | wslc --session rokorag exec -i rokorag-rokorag /usr/local/bin/rokorag-secret-entrypoint python -`. The fixture parses two synthetic 16-page PDFs, embeds three batches of twelve texts and inserts the vectors into a temporary table while exercising a 5,000-row HNSW index. Check for successful completion, service restarts and OOM kills. Restore the original profile and verify readiness.

The workload exercises concurrent parsing, embedding, insertion and search on the internal service endpoints. Model choice, input complexity and concurrency affect peak memory. Repeat qualification when changing worker models, reserve allowances or the service mix.
