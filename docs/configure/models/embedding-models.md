# Embedding model preparation and validation

## Test a small collection first

When choosing a new embedding model, test a small, representative collection before
building a large corpus. Try several realistic searches and check the passages.
Models with similar benchmark scores can perform differently on your content.
After documents exist, changing the selected model automatically starts a mandatory
corpus-wide re-embedding job from stored chunks. The prior model and vectors remain
searchable until the staged corpus and profile switch together.

1. Use a small watched folder containing representative document formats and topics.
2. Select the embedding model in **Pipeline Config → Embeddings**. Resolve/download errors must
   be corrected before the new selection becomes active.
3. Index that folder. Include a long document whose useful
   answer occurs well after the first 512 tokens.
4. Ask several known-answer questions through ChatGPT or Claude. Check the returned
   source passages, not just the final answer. Both clients use the same retrieval backend.
5. Add the larger collection only after the sample results are satisfactory.

## Where model rules come from

Local FastEmbed preparation reads the publisher's `config_sentence_transformers.json`
prompts and `sentence_bert_config.json` sequence limit, alongside the tokenizer files
used by the actual FastEmbed artifact. Publisher JSON is fetched at configuration
time at a single pinned commit; no publisher Python code is executed. The resolved
policy and provenance are cached in `rokorag-preparation-v1.json` beside the model cache.
Normal searches and indexing use this cache without a Hugging Face network request.

The effective limit is the smallest valid limit from the embedding configuration
and the runtime tokenizer. Sentinel values meaning “unspecified” are ignored.
Exact-name exceptions in `fastembed_service/preparation.py` cite model cards where
machine-readable prompts are incomplete. Conflicting instructions, unknown
query/document treatment, or unsupported inference backends prevent activation;
absence of a prompt file is not evidence that no prompt is needed.

The first cloud adapter covers OpenAI `text-embedding-3-small`,
`text-embedding-3-large`, and `text-embedding-ada-002`: `cl100k_base`, 8,192 tokens,
and no text prefix. The tokenizer is included in the API, worker, and console
images. Cohere `embed-english-light-v3.0` has a native 508-token policy. Other
models use the unverified-cloud reference policy or an explicit character limit;
an OpenAI-compatible URL alone does not establish model-specific semantics.

References: [Sentence Transformers prompts](https://www.sbert.net/examples/sentence_transformer/training/prompts/README.html),
[Arctic model card](https://huggingface.co/Snowflake/snowflake-arctic-embed-l),
[OpenAI embedding guide](https://developers.openai.com/api/docs/guides/embeddings).

## Chunking and query behavior

All parser outputs pass through token-aware preparation. Existing chunks that fit
are retained. Oversized chunks are split at paragraph/sentence boundaries where
possible, with tokenizer offsets as the fallback and approximately 10% token
overlap. Prefixes and special tokens count toward the limit. Original source slices
are stored rather than decoded tokenizer text; existing NUL sanitation still runs
before preparation. Separate parser chunks are not merged.

Arctic receives `Represent this sentence for searching relevant passages: ` on
queries only. The preparation adapter owns prefixes and calls the verified
backend's plain-text embedding method so the instruction is not added twice.
Oversized document requests bypassing preparation are rejected. Oversized search
queries receive an error asking the caller to shorten the query.

Local internal endpoints are `POST /preparation/resolve`,
`GET /preparation/{model_name}`, `POST /prepare-documents`, and
`POST /preparation/count`. Preparation and embedding requests carry the resolved
preparation ID to detect configuration changes during a file generation.

## Existing indexes and rollout

Rebuild FastEmbed, the RokoRAG API, indexing workers, and console, and apply indexing
migration `025_embedding_preparation.sql` through the normal deployment workflow.
Deploy these together: old FastEmbed instances do not provide preparation endpoints.
The Compose topology does not change. No full-corpus reindex runs as part of the migration.

A query-only correction preserves compatible document vectors. Arctic's existing
unprefixed vectors therefore remain searchable. Changing document prefixes creates
a different embedding space. Unknown legacy vectors are never relabeled.
Cloud embedding spaces additionally record the underlying provider model, because
a model deployment ID can be edited to point at another model. Older cloud
vectors identified only by deployment ID require reindexing; they are not assumed
to belong to the currently configured provider model.

Completed generations record a preparation revision including the model identity,
dimensions, tokenizer, document instruction, input limit, and chunker version.
Query instructions are excluded. A model or document-preparation change starts a
durable rebuild across all indexed documents, including inactive folders. The worker
re-prepares and embeds stored `document_chunks.chunk_text`; it never invokes a
parser. File updates wait until the rebuild completes or is cancelled, while
deletions remove documents. A failed rebuild retains the old index and can be
resumed or cancelled in Pipeline Config → Embeddings. With no indexed documents, a new selection
activates immediately.

Run the read-only audit inside the updated API container:

```sh
python -m app.services.embedding_audit --limit 20
```

Omit `--limit` to inspect all indexed documents in active folders. Each JSON line
reports a document ID/path, chunk count, oversized chunks, incompatible chunks,
and whether its preparation revision is outdated. Paths are included for repair;
chunk text and vectors are not printed. The audit makes no database changes and
does not enqueue work. Force re-index remains available for repairing specific
source documents. Older generations without revision metadata are reported as
outdated even if their chunks happen to fit.
