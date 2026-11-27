# RokoRAG authorized search API

Search and document listing require a Native-validated user access token and document
permission checks. Personal mode and Microsoft Entra enterprise identity are supported for Claude and
ChatGPT; see [chat clients](../configure/chat-clients/README.md) and
[enterprise identity](../configure/chat-clients/enterprise-identity.md).

MCP exposes `search`, `list_collections`, `list_documents`, `get_document` and
`get_source_document`. Public tool responses omit internal `request_id`, physical
or logical `path`, and `subject_verified` fields. Document results expose the
name, document ID and optional `source_url`, plus their tool-specific fields.
`ocr_requested` is internal document metadata, not a public MCP identity field.
`POST /api/v1/documents/source` accepts a document ID and returns an authorized
original-document link; it backs `get_source_document`.

## Reading indexed document text

MCP `get_document(document_id, cursor=None, max_chars=16000)` reads a document
returned by search or listing. The backend is `POST /api/v1/documents/get` with
the same JSON fields, bearer token, provider header and `rokorag.search` scope.
`document_id` is a UUID; `max_chars` accepts integers 1–32,000. Extra fields are rejected.

The internal backend response contains `request_id`, `document_id`, `name`, logical `path`,
`segments`, `next_cursor`, and `subject_verified`. Each segment contains `chunk_id`,
`chunk_index`, zero-based Unicode character `offset`, and `text`. Up to 100 segments
are returned per page, within the character budget. Pass `next_cursor` with the same
document ID until null; the character budget may change between pages.

This returns stored indexed text in chunk order, retaining overlap and repeated
headings. It is not an original-file download, fresh extraction, or a guarantee of
complete source text. Empty documents return empty segments and no cursor. Only
current-generation chunks from completed indexed documents in active folders are
read; no embedding service or active-model compatibility is required.

Native permission checks run on every page, including reused cursors. The explicit
development authorization bypass behaves as for search and listing. Text and paths
are excluded from retrieval diagnostics. Native remains responsible for SID resolution.
Authentication is revalidated and document generation/path/state rechecked before return.

Opaque cursor hashes and document/generation/chunk positions are stored in PostgreSQL
for one hour, with expired rows cleaned when saving new cursors. Missing, inactive,
unsupported and denied documents share a generic 404. Invalid credentials return 401;
malformed, expired or wrong-document cursors return 422; authorized documents changed
during retrieval or reindexed between pages return 409 (restart without a cursor).
Dependency failures return 503. The existing MCP timeouts and response cap apply.

Apply migration `027_document_retrieval_cursors.sql` and update backend/MCP services.
No new Native RPC or OAuth scope is required. In Claude connector management, allow
the new `get_document` tool and start a new chat.

## Authorized document listing

### Document collections

Each active watched folder on an active Native source is a document collection.
Use MCP `list_collections(name_contains="", limit=25, cursor=None)` (backend
`POST /api/v1/collections/list`) to discover collections readable by the connected
identity. Native checks directory read permissions before names are returned.
This does not grant access to individual files, which are still checked separately.

The response contains `results` with `collection_id` and `name`, and `next_cursor`.
The ID is the watched-folder UUID. Names use the final folder component, or the
configured source display name for a source root. Physical paths and document
counts are not exposed. Empty and not-yet-indexed collections can be listed.
Names can repeat; clarify ambiguous names instead of guessing.

`name_contains` is a case-insensitive literal substring (maximum 512 characters).
`limit` accepts 1-100, default 25. Continue with the same name filter until
`next_cursor` is null, including after an empty page. Each request checks at most
1000 directories. Opaque cursor hashes are stored for one hour; permissions are
checked again on every page. Expired or filter-mismatched cursors return 422.

Both `search` and `list_documents` accept optional `collection_ids` (at most 100
UUIDs, deduplicated and sorted). Omitted or empty means unrestricted by collection.
Any selected collection may match; collection, extension, name/path and exclusion
filters combine with AND wherever those modifiers are supported. Filtering happens
before candidate limits, and search result budgets apply afterwards.

For example, discover Sales reports, then search with:

```json
{"query":"sales trends", "collection_ids":["<returned UUID>"],
 "extensions":["pdf","docx"], "exclude_document_ids":[],
 "limit":50, "max_tokens":16000, "max_excerpts_per_document":2}
```

Search hits and document-listing entries include `collection_id`. Membership follows
the document's watched-folder assignment. A separately watched nested folder is a
separate collection and is not included implicitly when selecting its parent.
Search further by retaining the collection/extension filters and adding returned
document IDs to `exclude_document_ids`. Listing continuations require the same
normalized collection IDs and other filters.

Supplied collection IDs are authorized on each filtered request. Unknown, disabled,
and inaccessible IDs all return the same generic 404 without identifying the failed
ID. Dependency failures remain errors, not empty discovery results. Unfiltered
search retains its existing per-document authorization behavior.

Deploy backend/MCP updates and migration `037_collections.sql`. Existing unfiltered
document-listing cursors default to an empty collection filter. Refresh client tool
discovery to see `list_collections`. No Native update or reindex is required.

### File-extension filters

`search` and `list_documents` share an optional `extensions` list, with identical
behavior for local and remote connectors. For JPEG files whose indexed content
mentions RokoRAG, use:

```json
{"query": "RokoRAG", "extensions": ["jpg", "jpeg"], "limit": 10}
```

To enumerate JPEG filenames containing RokoRAG without semantic search, use
`list_documents(name_contains="RokoRAG", extensions=["jpg", "jpeg"])`.
Content search remains relevance-based; the extension filter is exact.

Omitted or empty extensions means all file types. Up to 20 values of 1-32
characters are accepted: letters, digits, underscores, plus signs and hyphens.
Case, surrounding whitespace and one leading dot are normalized, then values
are deduplicated and sorted. Wildcards, paths, empty strings and multiple dots
are rejected. `jpg` and `jpeg` are separate suffixes: request both for JPEGs.

Matching uses the final filename suffix, not MIME sniffing: `photo.jpg.png` is
a PNG, `scan.JPG` matches `jpg`, and extensionless files or a dotfile named `.jpg`
do not match. Search applies the filter before candidate limits in both HNSW and
exact fallback queries. Listing combines it with filename and folder filters.
All matching candidates still undergo the existing authorization checks.

Listing cursors bind the normalized extensions along with the other filters.
Changing filters requires restarting without a cursor; equivalent spelling or
ordering does not. Existing unfiltered cursors remain usable.

Apply indexing migration `036_document_extensions.sql` and redeploy the server.
It adds a filename-expression index and a cursor filter column, without parsing,
embedding or a full reindex. The existing desktop bridge forwards the tool schema
and arguments without modification. No Native update or bridge replacement is
required. Refresh the chat client's tool list, or reconnect/start a new chat if
it continues to show the old schema.

### Listing request and response

MCP exposes `list_documents` alongside `search` for both chat providers, using the
existing `rokorag.search` scope. The backend endpoint is `POST /api/v1/documents/list`,
with the same bearer token and `X-RokoRAG-Chat-Provider` header as search.

```json
{
  "name_contains": "report",
  "path_prefix": "/data/rokorag/sources/native/<source-uuid>/reports",
  "extensions": ["pdf"],
  "limit": 25,
  "cursor": null
}
```

All fields are optional. `name_contains` is a case-insensitive literal substring
(maximum 512 characters); `%`, `_`, and `!` are literal characters. `path_prefix`
is a logical folder path (maximum 4,096 characters), matched case-insensitively at
a slash boundary, including descendants. Trailing slashes are normalized; backslashes,
NUL and `.`/`..` components are rejected. Omit filters to browse all accessible
indexed documents. `limit` defaults to 25 and accepts integers 1–100. Extra fields,
including caller-supplied identities, are rejected.

```json
{
  "request_id": "<UUID>",
  "results": [{"document_id": "<UUID>", "name": "report.pdf", "path": "<logical path>"}],
  "next_cursor": "<opaque continuation token or null>",
  "subject_verified": true
}
```

Listing returns one metadata entry per completed indexed document in an active
folder, ordered by document UUID. It needs no embedding service or matching embedding
model. Native checks document access before metadata is released; unsupported sources
are withheld. The explicit development document-authorization bypass behaves as in
search and must be disabled for permission acceptance testing. Candidate paths and
names are not emitted to listing authorization traces.

Each request examines at most 1,000 candidates. Short or empty pages may have a
`next_cursor`; continue until it is null. Supply the same filters on subsequent
requests (the limit may change). Cursors are random, reveal no document identifiers,
and expire after one hour. PostgreSQL stores their hashes, filters and continuation
positions; expired rows are removed when new cursors are saved. Every page validates
the caller and performs fresh authorization, even if a cursor is reused by another
caller. No snapshot or total count is provided: concurrent changes can affect later
pages, and new documents ordered before the continuation point require a new listing.

Listing returns 401 for invalid/inactive credentials, 422 for invalid inputs or
expired/unknown/filter-mismatched cursors, and 503 for unavailable dependencies.
It uses the same MCP 90-second HTTP inactivity timeout, five-second connect timeout,
and 512,000-byte response cap as search. It returns no excerpts or download capability.

Deployment must apply indexing migration `026_document_listing_cursors.sql` and
update the backend and MCP images. Native requires no new RPC. Clients may need to
refresh tool discovery to see `list_documents`.

### Diagnosing missing MCP tools

The MCP services emit structured INFO records prefixed `MCP_DISCOVERY`, independent
of content tracing. `startup` records list registered tools and a SHA-256 fingerprint
of deployed MCP Python source and tool definitions (not a Git revision). Each server
instance has a separate identifier. Actual authenticated `tools/list` dispatches emit
`request` and `response` records joined by a generated exchange ID; responses name
the tools returned. Failures record only the exception type. Credentials, caller
identities, request bodies and document contents are excluded.

Direct local tool inspection and SDK cache refreshes do not produce discovery
request records. To inspect Claude discovery after a reconnect in PowerShell:

```powershell
docker service logs --since 10m rokorag_mcp-claude 2>&1 | Select-String 'MCP_DISCOVERY'
```

If a response lists both tools, investigate client discovery/filtering. A response
with only one tool identifies the answering instance and fingerprint for deployment
investigation. No request record means no authenticated discovery reached that
instance; check routing, authentication, and connector configuration before assuming
a client cache. A startup record alone does not prove public discovery succeeded.

## Configuration and boundary

Use `MCP_AUTH_MODE=native_single_user` with Native pairing and the configured Native
OAuth issuer. Development mode, fixed SID injection and test-folder settings are
removed. Search considers compatible indexed documents in all active folders,
filtering them through Native before releasing content or metadata. See
[how document permissions are checked](../configure/chat-clients/personal-sign-in.md#how-document-permissions-are-checked).

## MCP connection method

ChatGPT and Claude use separate named Cloudflare tunnels and public HTTPS MCP
addresses. Configure them in Chat clients. See the
[ChatGPT setup guide](../configure/chat-clients/chatgpt-remote.md) and [Claude setup guide](../configure/chat-clients/claude-remote.md).
Direct Streamable HTTP/HTTPS access is also a supported connection approach for
local LLM chat applications with an MCP client. HTTPS uses deployment-provided
TLS termination in front of the HTTP MCP server. Public versus private access is
determined by routing and firewall configuration, not a separate MCP transport.
Direct HTTPS access is an optional connection path alongside Cloudflare tunnels.
Direct HTTPS access is configured in Chat clients. ChatGPT's Cloudflare route
targets the internal service `mcp:8025`.

## Request

`POST /api/v1/search`, JSON, with `Authorization: Bearer <Native user access token>`.

```json
{
  "query": "How are refunds handled?",
  "limit": 10
}
```

Query is trimmed, 1-4,000 characters. Limit is an integer from 1-50, default 10.
Both search and document listing accept the optional `extensions` filter described below.
Extra fields are rejected, including subjects, SIDs and folder overrides. Native
validates the token before candidate retrieval and again after permission filtering.

### Broader research and searching further

Local and remote connectors share these optional search controls:

| Parameter | Default | Range | Meaning |
| --- | --- | --- | --- |
| `limit` | 10 | 1-50 | Maximum excerpts |
| `max_tokens` | 8000 | 1000-32000 | Combined excerpt text in reference tokens |
| `max_excerpts_per_document` | 2 | 1-50 | Maximum excerpts from each document |
| `exclude_document_ids` | `[]` | Up to 1000 UUIDs | Omit previously seen documents |

Token counts use the existing `cl100k_base` reference tokenizer. They are not
Claude's exact token usage, and metadata is outside the text budget. Exclusions
are deduplicated and applied before the candidate limit in both HNSW and exact
search. Unknown IDs are harmless; their existence is not disclosed.

For broad research, request `{"query":"What do we know about DataHow?",
"limit":50,"max_tokens":16000,"max_excerpts_per_document":2}`. For focused
research, increase the per-document cap, for example to 10. Use `get_document`
to read a selected document in depth.

To search further, repeat or refine the query and pass accumulated returned
document UUIDs in `exclude_document_ids`. This finds additional sources, not
additional passages from excluded documents. It is not exhaustive pagination
and does not create a server-side search session. Use `list_documents` to
enumerate files matching metadata filters.

Deploy the updated backend and MCP images and refresh client tool discovery.
These controls require no database migration, Native update, or reindex.

## Response

```json
{
  "request_id": "<UUID>",
  "results": [{
    "document_id": "<UUID>",
    "chunk_id": "<UUID>",
    "chunk_index": 0,
    "text": "Original indexed excerpt",
    "source": {"name": "policy.pdf", "path": "<logical source path>"},
    "score": 0.82
  }],
  "truncated": false,
  "subject_verified": true
}
```

Score is cosine similarity (`1 - cosine distance`), not confidence/probability.
Documents are ranked by their best chunk's distance, with chunk UUID breaking ties.
Results take one excerpt from each document in that order, then repeat in rounds
up to the per-document cap. At most `limit` excerpts and `max_tokens` reference
tokens of text are returned. Exact duplicate excerpt text is suppressed;
only a bounded candidate window is examined, so fewer than `limit` results can
be returned. `truncated` reports omitted candidates or clipped text, not an exact
count of all matching database records. Empty results return 200 with an empty
list. No page/heading metadata is fabricated. Source paths are references, not
promises of browser-accessible download links.

Both API and MCP responses include `returned_excerpts`, `returned_documents`,
`text_tokens`, `token_encoding`, effective `limit`, `max_tokens`, and
`max_excerpts_per_document`. Counts describe returned, authorized evidence only.
Each excerpt has `shortened`, true if its text was clipped to the remaining budget.
Clipping preserves a valid Unicode prefix. `limiting_reasons` can contain
`excerpt_limit`, `token_budget`, `per_document_cap`, or `candidate_limit`.
These indicate omitted evidence, not a count or guarantee of further relevant
documents. `truncated` is true when any of these limits omitted evidence.

## Retrieval and model compatibility

Use the active embedding route/model/dimensions to embed the query. FastEmbed has
an explicit query-embedding mode; cloud requests go through the Bifrost model gateway. Migration
`022_chunk_embedding_space.sql` adds the model-space marker to newly saved chunks.
It fingerprints the configured model reference, dimensions, document format and
underlying provider model, independently of the route. Providers must use the same model reference to share an
embedding space; aliases are not automatically resolved. Changing from the earlier
route-inclusive fingerprint requires a re-index of affected documents. Old chunks are
not backfilled by guessing: re-index documents with the current embedding model.
Unknown or incompatible embedding spaces and dimensions are excluded. Only completed
documents and their current-generation chunks are searched.
An empty/not-yet-completed corpus can return no matches.

The model marker identifies configuration, not immutable upstream model weights.
Replacing weights or mutating a model deployment in place requires full re-index;
immutable model revisions remain future work. HNSW indexes accelerate eligible
spaces, with bounded exact fallback. See [search indexes](../operate/search-indexes.md)
for dimensional limits, build lifecycle and diagnostics.

## Failure and time bounds

- 401: missing, invalid or inactive user access token.
- 422: request validation failure.
- 409: search model not ready, invalid query embedding or invalid Native authorization decisions.
- 503: unsupported/disabled authorization, unavailable dependencies or query timeout.
  FastEmbed also returns 503 when embedding capacity is occupied.

PostgreSQL connects within five seconds and statements have a 15-second timeout.
Local query embedding has a 15-second socket timeout; cloud calls retain the
existing model gateway client's 60-second socket timeout per request. MCP uses a
90-second HTTP inactivity timeout and five-second connect timeout, with no
automatic retries and a 512,000-byte decoded response cap. These are not a strict
end-to-end execution deadline. Cancelling an MCP request cancels its outgoing
HTTP wait; already running synchronous backend/provider work may finish under
its own timeout. Stronger cancellation propagation remains follow-on work.

Errors returned by MCP are sanitized; do not log query/chunk contents or the SID.

## Authorization boundary

Native validates the complete user token over the paired controller channel and
checks file access under the approved Windows token. RokoRAG enforces its decisions.
Unsupported sources, stale indexed content and permission denials cannot produce
hits. No authentication failure falls back to anonymous search. The tunnel runtime
key authenticates transport, not the user. Claude and enterprise identity mapping are implemented; live acceptance depends
on client and identity mode. Fully on-premises chat deployment remains separate work.

## Authorization batch limits

The gRPC file-authorization batch limit is 1,000 paths; the local chat HTTP
authorization path accepts at most 100 files per request. These are separate
interfaces, not interchangeable search-result limits.
