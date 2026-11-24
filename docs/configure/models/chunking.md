# Docling chunker choice

Embedding request batches default to 8 chunks for local FastEmbed and 64 for
cloud Bifrost. Saved custom batch sizes take precedence (range 1–256). These
settings control chunks per request, not chunk length or request concurrency.
Workers read the saved value once per file; changes apply to subsequent files.
The pipeline buffer limit bounds text and vector storage, not GPU inference
memory. Local batch sizes may need reducing for the selected model and GPU.

The indexing file runner always uses `/v1/chunk/hierarchical/file`.
`DOCLING_CHUNKER` affects the separate conversion helper, not indexing. The legacy
`DOCLING_CONVERT_ENDPOINT` setting has no runtime consumer and does not select the
indexing endpoint.

Docling's [chunking documentation](https://docling-project.github.io/docling/concepts/chunking/)
describes the choices:

| Chunker | Behavior | Tradeoff |
| --- | --- | --- |
| Hierarchical | Uses detected document elements and their structure; merges list items by default. | Structural boundaries do not guarantee an embedding model's token limit. |
| Hybrid | Starts with hierarchical chunks, splits oversized chunks using a tokenizer, and optionally merges smaller peers. | Requires choosing a tokenizer and token budget appropriate to the embedding model. |

RokoRAG reads Docling's returned chunk text and splits it to the **Target chunk
size (reference tokens)** configured on the Embeddings page. This defaults to
400 `cl100k_base` tokens and accepts integers from 32 to 8,192 for either cloud
or local models. It is a maximum preparation target, not a promise that every
chunk will reach that length. The model's own tokenizer and input limit, when
available, and any configured character limit can split chunks further.
Confirmed provider input-size rejections are split and retried; the Indexing
page displays resettable rejection counters.

Changing the target with indexed documents requires rebuild confirmation.
Rebuilds split existing chunks when necessary; increasing the target does not
merge old chunks or reconstruct the original document. Reprocess source
documents if you need fresh Docling chunk boundaries. The runner does not
currently preserve Docling's chunk metadata.

Deploy database migration `ai/015_chunk_target_tokens.sql` with the updated
Console and workers. Existing profiles and older rebuild snapshots default to
400. The preparation fingerprint for the default remains unchanged.
Token-limit handling and retrieval quality should be measured before making
another chunker change; neither chunker has been established as better for this
corpus by a retrieval benchmark.

OCR is a separate conversion step. OCR remains enabled, with one full-page OCR
fallback when a PDF yields no nonblank chunk text. Switching chunkers does not
replace that fallback. Existing indexed files are not automatically reprocessed
when the chunker changes.

A successful conversion that still yields no text is recorded as skipped with
reason `no_text` and displayed as **No text**. It completes the task without
incrementing failed or indexed counts. Conversion errors remain failures.
