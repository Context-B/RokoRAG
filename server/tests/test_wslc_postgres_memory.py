"""Verify PostgreSQL budget enforcement using the WSLC planner and the packaged Percona entrypoint.

Pytest renders a Windows service, starts isolated networkless containers with
disposable volumes, and removes them after testing restart and replacement.
"""
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest

from scripts.deployment.tde import GENERATE_KEYRING
from scripts.deployment.windows_plan import resolve
from tests.test_swarm_deploy import configuration

ROOT = Path(__file__).resolve().parents[1]


def test_legacy_postgres_limit(tmp_path):
    """GIVEN a legacy 2 GiB profile WHEN planned directly THEN its PostgreSQL limit is exactly 2,048 MiB."""
    config = configuration()
    config.update(observability=False, wsl_containers={"postgres_memory_gib": 2})
    stack, _ = resolve(config, None, tmp_path)
    postgres = stack["services"]["postgres"]
    assert postgres["deploy"]["resources"]["limits"]["memory"] == "2048m"
    assert postgres["environment"]["ROKORAG_POSTGRES_MEMORY_MIB"] == "2048"


@pytest.mark.skipif(os.environ.get("RUN_POSTGRES_IMAGE_TEST") != "1", reason="Requires local Percona image and Docker")
@pytest.mark.parametrize("budget", [884, 1024, 2048, 2815, 8192])
def test_wslc_postgres_memory(tmp_path, budget):
    """GIVEN a saved MiB budget WHEN PostgreSQL restarts or is replaced THEN limits, data and indexes survive."""
    config = configuration()
    config.update(observability=False, wsl_containers={"postgres_memory_mib": budget})
    stack, _ = resolve(config, None, tmp_path)
    service = stack["services"]["postgres"]
    image = service["image"]
    name = "rr-budget-" + uuid4().hex
    data, keys = name + "-data", name + "-keys"

    def docker(*args, check=True):
        """Run Docker against only this fixture's named containers and volumes, returning stdout."""
        return subprocess.run(["docker", *args], capture_output=True, text=True, check=check, timeout=180).stdout.strip()

    def query(sql):
        """Execute SQL in the encrypted fixture database and return its unaligned result."""
        return docker("exec", "-u", "postgres", name, "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-c", sql)

    def start():
        """Start the rendered service with the release's real TDE scripts and an isolated Native-key substitute."""
        args = ["create", "--pull=never", "--name", name, "--network", "none", "--user", "0",
                "--memory", service["deploy"]["resources"]["limits"]["memory"],
                "--shm-size", service["shm_size"],
                "-v", f"{data}:/var/lib/postgresql", "-v", f"{keys}:/run/rokorag-keys",
                "-e", "POSTGRES_DB=fixture", "-e", "POSTGRES_USER=postgres", "-e", "POSTGRES_PASSWORD=fixture",
                "-e", "PGDATA=/var/lib/postgresql/18/docker", "-e", "POSTGRES_INITDB_ARGS=--encoding=UTF8",
                "-e", "ROKORAG_POSTGRES_MEMORY_MIB=" + service["environment"]["ROKORAG_POSTGRES_MEMORY_MIB"]]
        docker(*args, "--entrypoint", "/bin/bash", image, "/postgres-start.sh", *service["command"])
        # The Docker daemon can be remote. Copy the release text with its packaged Linux line endings.
        for file, target in [("postgres-start.sh", "/postgres-start.sh"),
                             ("postgres-init-tde.sh", "/docker-entrypoint-initdb.d/00-tde.sh")]:
            staged = tmp_path / file
            staged.write_bytes((ROOT / "deployment/swarm" / file).read_text().encode())
            docker("cp", str(staged), f"{name}:{target}")
        docker("start", name)

    def verify_ready():
        """Wait for the final PostgreSQL process and verify the cgroup and live SQL settings."""
        for _ in range(60):
            if docker("exec", name, "bash", "-c", "cat /proc/1/comm", check=False) == "postgres":
                try:
                    if query("SELECT 1") == "1":
                        break
                except subprocess.CalledProcessError:
                    pass
            time.sleep(1)
        else:
            pytest.fail(docker("logs", name))
        assert int(docker("inspect", "-f", "{{.HostConfig.Memory}}", name)) == budget << 20
        assert int(docker("exec", name, "cat", "/sys/fs/cgroup/memory.max")) == budget << 20
        sizes = query("SELECT " + ",".join(f"pg_size_bytes(current_setting('{key}'))/1048576"
                      for key in ("shared_buffers", "effective_cache_size", "maintenance_work_mem", "work_mem")))
        connections, workers = map(int, query("SELECT current_setting('max_connections'), "
                                               "current_setting('max_parallel_workers')").split("|"))
        assert list(map(int, sizes.split("|"))) == [budget // 4, 3 * budget // 4, budget // 16,
                                                    max(4, (budget - budget // 4) // (6 * (connections + workers)))]
    try:
        docker("volume", "create", keys)
        docker("volume", "create", data)
        docker("run", "--rm", "--pull=never", "--network", "none", "--user", "0", "-v", f"{keys}:/keys",
               "--tmpfs", "/work", "--entrypoint", "bash", image, "-ec",
               'chown postgres:postgres /work; gosu postgres bash -ec "$1"; cp -p /work/tde.keyring /keys/', "fixture", GENERATE_KEYRING)
        start()
        verify_ready()
        query("CREATE EXTENSION IF NOT EXISTS vector")
        query("CREATE TABLE budget_data AS SELECT id, ARRAY[id::real,1]::vector(2) AS v FROM generate_series(1,50000) id")
        query("CREATE INDEX CONCURRENTLY budget_idx ON budget_data USING hnsw (v vector_l2_ops)")
        query("ALTER SYSTEM SET max_connections=40")
        docker("restart", name)
        verify_ready()
        docker("rm", "-f", name)
        start()
        verify_ready()
        assert query("SELECT count(*) FROM budget_data") == "50000"
        assert query("SELECT id FROM budget_data ORDER BY v <-> '[7,1]' LIMIT 1") == "7"
        assert query("SELECT indisready AND indisvalid FROM pg_index WHERE indexrelid='budget_idx'::regclass") == "t"
    finally:
        docker("rm", "-f", "-v", name, check=False)
        docker("volume", "rm", keys, data, check=False)
