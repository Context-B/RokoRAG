# Model changes and index rebuilds

The Embeddings page distinguishes **Chosen model** and **Prior model**.
Model changes re-index stored chunks into a separate index. Searches continue
against the existing index until switching; the prior provider must still work.
There is no mixing of scores or vectors from different models. Rebuilds with the
same embedding route and model space replace documents in the active index one
at a time. Each document stays searchable until its replacement is ready.

## Two operations

**Re-index stored chunks** checks source-file metadata before regenerating embeddings
from stored text. It requires source availability but does not read source contents.
It can split chunks further but cannot merge old chunks or restore parser metadata.
Missing stored text is a database integrity error: record the document/path,
mark it failed, and continue. Do not reread its source or retry automatically.

**Full rebuild from sources** scans all active configured folders, records a durable
inventory, reconciles discovered files, and removes confirmed-missing leftover
records before reading and parsing every discovered file. With an unchanged model,
it replaces each document in the active index. With a changed model, it builds a
replacement index.
It discovers new files even when they have never appeared in the database.

**Sync** uses the same scan, reconciliation, and explicit leftover-record pass.
After reconciliation it submits files to normal change detection: new and changed
files are indexed, unchanged files keep their existing results. Folder **Full
re-index** uses this same flow with forced processing in the current index; the
Embeddings page's **Full rebuild** only builds a separate replacement for a model change.

Phases are shown as Scanning folders, Reconciling files, Removing deleted
references, Submitting indexing work, and Indexing/Rebuilding. No executable work is submitted during
traversal. Scan-specific observations and checkpoints survive worker restarts;
RabbitMQ continues to own executable Sync work. Duplicate publication uses stable
message IDs and existing completion receipts.

The reverse pass examines stored documents, including records absent from the
active index. It only deletes missing files within successfully scanned scope.
Existing excluded files and records outside that scope are retained. Folder rules
and source identities are checked on resume and before deletion; changes require
a fresh scan. Incomplete traversal cannot unlock deletion or processing.
Both operations remove confirmed-missing files from all index versions before
embedding. Inaccessible files/folders wait for source recovery; transport errors,
permission failures, and unverified absence never delete records. Native must be
updated to return explicit confirmation of a missing file. Older Native responses
leave the document waiting with an update instruction. Progress includes a durable
**Deleted files removed** count. Incoming updates are deferred
during replacement construction and processed after switching or cancellation.
The initial inventory is fixed, excluding confirmed deletions. Newly discovered
documents do not continually move its completion target.

Folder indexing requests remain full source-indexing jobs when a model change is
pending. Their RabbitMQ deliveries wait for the replacement to activate or be
cancelled, then run the normal read/parse/chunk/embed pipeline. Progress reports
**Waiting for embedding model switch**; waiting files are not counted as skipped
or completed, and the original folder job retains pause/cancel controls. A paused
replacement must be resumed, replaced, activated after review, or cancelled before
these files can proceed. Background file-change notifications use the deferred
event queue and are replayed after the same boundary.

Search authorization remains mandatory. Retaining offline content does not
grant access when Native cannot verify the requesting user's permissions.

## Completion and failures

Individual document failures do not stop unrelated documents. Permanent errors
fail immediately. Other document errors get three total attempts, with delays
of one and five minutes. Source-access retries back off from one minute to an
hour and continue hourly. **Retry outstanding documents now** resets outstanding
attempts, including explicitly retrying a repaired missing-text error.

Provider/authentication/configuration/database failures pause the operation.
Rate limiting respects Retry-After with a minimum one-minute delay. Service
failures do not exhaust document attempts. A database outage may prevent a pause
record from being written; unfinished transactions remain retryable and cannot
activate an incomplete index.

For a model change, when document work and its bounded retries have settled,
at least 99% complete documents permits an automatic switch. Unresolved source checks block both
automatic and manual switching until source access is restored and checks succeed.
Confirmed deletions are excluded from the coverage denominator. Below 99%, the
admin can retry failed documents or confirm switching with reduced coverage.
There must be at least one complete replacement document unless the remaining
inventory is empty, in which case an empty replacement is valid.
The query path is checked before switching. Outstanding documents are excluded
from searches with the chosen model until successfully repaired. A same-model
operation does not switch indexes: successful documents replace their old vectors
transactionally, and failed documents keep their old searchable generation.
Cancelling this operation does not undo documents already replaced.

Source recovery continues after switching. A successful normal file update can
also repair an outstanding document. Previously published generations remain
searchable when an ordinary file update fails.

## Prior retention and repeated changes

Only model changes create a prior index. The oldest prior index is retained.
Subsequent switches discard intermediate
indexes and restart that oldest index's grace period. The default is seven days;
admins can choose 1–365 days. Changing retention recalculates expiry from the most
recent switch, so shortening it may make an index immediately eligible for cleanup.

**Delete prior index now** removes its vectors and version membership after
confirmation. Durable text is retained for retries. Confirmed document deletions
remove that document from every version. Retained text from old generations is
not automatically garbage-collected by this release and consumes storage.

**Restore prior index** checks model availability before atomically restoring
the snapshot. It cancels conflicting replacement work and discards the chosen
index. Later additions or updates may be absent. Permissions and confirmed
deletions are not rolled back. The retained snapshot becomes active, so there is
no separate prior index immediately after restoration.

Replacing pending work requires confirmation. Staged vectors are discarded;
durable text remains. Transaction and indexing locks prevent cancelled workers
from publishing late results. Searches pin a PostgreSQL snapshot so switching
and cleanup cannot remove rows from an already-running search.

## Storage checks

Confirmation displays an estimate based on retained text, target dimensions,
expected splitting and a 50% working-space margin. Full rebuilds are especially
uncertain because newly parsed text can differ substantially. This is an estimate,
not a reservation or guarantee covering all WAL/temporary-disk overhead.

Free-space reporting is optional. Set `POSTGRES_STORAGE_PROBE_PATH` in the Console
only to a separately mounted, verified view of the **actual PostgreSQL storage
filesystem**. A read-only mount suffices. Do not set it to Console container storage,
and do not use a single mount when database tablespaces span other filesystems.
Without that operator-provided mount the UI says available storage could not be
verified. Low space warns but allows confirmed continuation. Storage exhaustion
pauses processing and preserves published indexes.

## Deployment

Stop workers and apply the complete migration chain with the updated API, Console
and workers. Update Native with explicit missing-file verification before running
a rebuild. Unfinished full rebuilds restart through discovery before activation;
completed operations remain historical. Legacy unfinished Sync scans are marked
failed with a Resume instruction so their pre-reconciliation deliveries cannot
continue under the new workflow. Running, already-discovered Sync work may finish.
Rerun Sync or Full rebuild to reconcile stale entries already carried into an
active index; no filename/hash-based bulk deletion is needed.
The deployment workflow quiesces database consumers before a changed migration
job and redeploys them afterward. Manually managed deployments must stop those
consumers themselves. Allow temporary API/Console downtime during this schema
transition, and take a database backup before upgrading.

Migration 031 adopts existing published generations and staged successful rebuild
documents. Previously failed rebuilds become paused for explicit retry. Legacy
vector columns are cleared after copying; their table remains pipeline staging.
Migration 031 is intentionally forward-only; reconciliation is in 033 and in-place rebuilds require 034.
Later migrations must also be applied. For this upgrade, rolling back binaries requires
restoring the pre-upgrade database backup, not running a destructive down migration.
