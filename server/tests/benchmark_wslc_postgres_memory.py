"""Exercise PostgreSQL, parsing, and embedding together on a disposable WSLC installation.

Run this script inside the rokorag API container with a prepared 1024-dimensional
Snowflake model. main() sends synthetic PDFs and text to the internal services,
writes only PostgreSQL temporary data, and prints the completed search count.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from queue import Queue
from threading import Event
import time
from uuid import uuid4

import httpx
import psycopg


def sample_pdf(pages=16):
    """Return a small, valid multi-page text PDF without an external fixture or renderer."""
    text = b"BT /F1 16 Tf 40 700 Td (RokoRAG memory qualification: simultaneous search and ingestion.) Tj ET"
    # Catalog, page tree, font, and text stream precede the page objects in the PDF cross-reference table.
    children = " ".join(f"{5 + index} 0 R" for index in range(pages))
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Count {pages} /Kids [{children}] >>".encode(),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               f"<< /Length {len(text)} >>\nstream\n".encode() + text + b"\nendstream"]
    objects.extend([b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    b"/Resources << /Font << /F1 3 0 R >> >> /Contents 4 0 R >>"] * pages)
    document = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, content in enumerate(objects, 1):
        offsets.append(len(document))
        document.extend(f"{number} 0 obj\n".encode() + content + b"\nendobj\n")
    xref = len(document)
    document.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        document.extend(f"{offset:010d} 00000 n \n".encode())
    document.extend(f"trailer\n<< /Root 1 0 R /Size {len(objects) + 1} >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(document)


def exercise_database(finished, batches):
    """Build and search a temporary vector index while inserting the supplied embedding batches."""
    searches = 0
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        connection.execute("CREATE TEMP TABLE qualification_vectors (v vector(1024))")
        # Enough rows for the planner to select HNSW while keeping the evaluation repeatable.
        connection.execute("INSERT INTO qualification_vectors SELECT array_fill((n/5000.0)::real, ARRAY[1024])::vector "
                           "FROM generate_series(1,5000) n")
        connection.execute("CREATE INDEX ON qualification_vectors USING hnsw(v vector_l2_ops)")
        while not finished.is_set() or not batches.empty():
            if not batches.empty():
                for vector in batches.get():
                    connection.execute("INSERT INTO qualification_vectors VALUES (%s::vector)", (json.dumps(vector),))
            rows = connection.execute("SELECT v FROM qualification_vectors ORDER BY "
                                      "v <-> array_fill(0.5::real, ARRAY[1024])::vector LIMIT 8").fetchall()
            assert len(rows) == 8
            searches += 1
            time.sleep(0.05)  # Allow conversion and embedding to contend with repeated interactive searches.
    return searches


def embed(text, batches):
    """Request twelve document vectors and queue them for insertion on the search connection."""
    request = str(uuid4())
    body = dict(input_type="document", model_name="snowflake/snowflake-arctic-embed-l", texts=[text] * 12,
                dimensions=1024, context=dict(embedding_request_id=request, generation_id=request,
                                              file_path="qualify.pdf", chunk_index=0))
    # A cold CPU model can take minutes to initialize on the reduced-memory guest.
    response = httpx.post("http://fastembed:8020/embed", json=body, timeout=300)
    if response.is_error:
        raise RuntimeError(f"Embedding service returned {response.status_code}: {response.text[:500]}")
    vectors = response.json()["embeddings"]
    assert len(vectors) == 12
    batches.put(vectors)


def convert(client):
    """Return parsed PDF chunks, respecting Docling's explicit temporary admission refusal."""
    # The first response can arrive while the sole worker is still releasing its conversion slot.
    deadline = time.monotonic() + 300
    while True:
        response = client.post("http://docling:5001/v1/chunk/hierarchical/file",
                               files={"files": ("qualify.pdf", sample_pdf(), "application/pdf")},
                               data={"convert_do_ocr": "false", "include_converted_doc": "true",
                                     "convert_to_formats": "json"})
        if response.status_code == 503 and response.headers.get("x-rokorag-parser-busy") == "1" and time.monotonic() < deadline:
            time.sleep(int(response.headers["retry-after"]))
            continue
        if response.is_error:
            raise RuntimeError(f"Docling returned {response.status_code}: {response.text[:500]}")
        data = response.json()
        assert data["documents"] and all(doc["status"] == "success" for doc in data["documents"])
        return data["chunks"]


def main():
    """Run two PDF conversions, three embedding batches and concurrent searches, or fail on a service error."""
    finished, batches = Event(), Queue()
    with ThreadPoolExecutor(3) as pool, httpx.Client(timeout=300) as client:
        database = pool.submit(exercise_database, finished, batches)
        try:
            embedding = pool.submit(embed, "initializing evaluation embedding", batches)
            for _ in range(2):
                chunks = convert(client)
                embedding.result()
                embedding = pool.submit(embed, chunks[0]["text"], batches)
            embedding.result()
        finally:
            finished.set()
        searches = database.result()
        if not searches:
            raise RuntimeError("No vector searches finished during qualification.")
        print(f"Parsed 32 pages, ingested 36 embeddings, completed {searches} search batches.")


if __name__ == "__main__":
    main()
