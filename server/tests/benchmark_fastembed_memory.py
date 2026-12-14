"""Measure the installed FastEmbed service in a disposable CPU replica with its prepared model mounted.

Run this module inside the FastEmbed image with EMBEDDING_CONCURRENCY set. main()
prints JSON memory samples and timings for the cold start and two concurrent request
waves. It reads cgroup and guest counters and sends synthetic inputs through the
real ASGI endpoint. The model cache may be mounted read-only.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from threading import Barrier, Event, Lock, Thread
import time


def memory():
    """Return cgroup working-set bytes and Linux guest available bytes at this instant."""
    root = Path("/sys/fs/cgroup")
    stats = dict(line.split() for line in (root / "memory.stat").read_text().splitlines())
    working = int((root / "memory.current").read_text()) - int(stats["inactive_file"])
    available = next(line for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemAvailable:"))
    return working, int(available.split()[1]) * 1024


def main():
    """Sample cold startup and verify concurrent inference on the same model using short and long inputs."""
    phase = "cold"
    measurements = {}
    finished = Event()

    def sample():
        """Track per-phase peaks and guest minima, including time spent loading the model."""
        while not finished.is_set():
            current_phase = phase
            working, available = memory()
            peak, minimum = measurements.get(current_phase, (0, available))
            measurements[current_phase] = (max(peak, working), min(minimum, available))
            finished.wait(0.05)  # Capture short-lived inference buffers without Docker CLI sampling overhead.

    sampler = Thread(target=sample, daemon=True)
    sampler.start()
    from fastapi.testclient import TestClient
    from fastembed_service.main import app, model_manager

    model = "snowflake/snowflake-arctic-embed-l"
    slots = int(os.environ["EMBEDDING_CONCURRENCY"])
    backend = model_manager._load_model(model)
    original_embed = backend.embed
    entered = []
    lock = Lock()
    gate = Barrier(slots)

    def synchronized_embed(*args, **kwargs):
        """Rendezvous inside inference, after admission and cache lookup, proving every requested slot is active."""
        with lock:
            entered.append(time.time())
        gate.wait(timeout=120)  # Abort a rejected or missing peer instead of hanging a qualification run.
        yield from original_embed(*args, **kwargs)

    backend.embed = synchronized_embed
    result = {}
    try:
        with TestClient(app) as client, ThreadPoolExecutor(slots) as pool:
            for label, count, text in (("typical", 4, "A document about embedding memory."),
                                       ("full", 8, "document " * 480)):
                # Eight chunks fill the shipped local embedding batch. 480 one-token
                # words leave space for the 512-token model's framing tokens.
                phase = label
                entered.clear()

                def request(index):
                    """Send a request per slot and reject incomplete embeddings or admission failures."""
                    body = dict(model_name=model, texts=[text] * count, dimensions=1024,
                                context=dict(embedding_request_id=str(index), generation_id="qualification",
                                             file_path="fixture.txt", chunk_index=0))
                    response = client.post("/embed", json=body)
                    response.raise_for_status()
                    vectors = response.json()["embeddings"]
                    assert len(vectors) == count and all(len(v) == 1024 for v in vectors)

                list(pool.map(request, range(slots)))
                assert len(entered) == slots
                result[label] = [max(entered), time.time()]
    finally:
        finished.set()
        sampler.join()
    print("QUALIFIED " + json.dumps(dict(slots=slots, bytes=measurements, intervals=result)), flush=True)


if __name__ == "__main__":
    main()
