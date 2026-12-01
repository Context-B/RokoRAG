# PostgreSQL backup and recovery strategy

> Historical design record, including the retired Databasus implementation. Not
> instructions: see [Backups](../../operate/backup-exports.md) and
> [Restore a backup](../../operate/restore-backup.md).

Setup generates a unique binary Percona keyring for each installation and stores
it once in Native's Windows Credential Manager. Application databases share its
principal key; `postgres` tables remain plain heap. The keyring is delivered to a
protected host RAM mount, not a Docker secret.

## Resumable TDE setup and reset

Setup saves the installation UUID before creating its key, retrieves the stored
key for verification before initializing PostgreSQL, and reuses it on retries.
Missing keys or ambiguous existing data stop setup without replacement or deletion.
Restore Native access and rerun setup, or explicitly reset the installation.

Reset requires the exact `reset <stack>` confirmation and deletes the whole
installation's application data and local credentials. Native keys are retained
indefinitely, including during Native outages. Before deletion, reset saves the
old UUID, public Native identity and key purpose in `retained-keys/<UUID>.json`
beside deployment state. Keep this reference for disaster recovery; it contains
no secret bytes. Fresh setup uses a new UUID and key. Keys have no automatic
expiry, retirement or deletion.

The previous fixed-key development installation requires an explicitly confirmed
reset before fresh setup; automatic conversion is not provided.

## Adopted direction: self-contained full backups

The selected replacement for Databasus is a nightly full physical backup,
including the WAL needed to make that backup consistent, encrypted with age.
Continuous WAL archiving, PITR and incremental backups are outside this first
version. **Optional encrypted exports with configurable local staging and local
or mounted CIFS/NFS destinations, in-place restore, and encrypted TDE keyring
inclusion in new backups are implemented. Replacement-installation recovery
remains deferred.** See [Backup exports](../../operate/backup-exports.md)
for setup, capacity, rollover and customer sweep responsibilities. Databasus is no longer
deployed; its host manager and browser controls are disabled. The legacy code
and documentation below remain for a separate cleanup.

RokoRAG is not the primary document store. Backups avoid repeating extraction,
embedding and indexing, and also preserve application and Keycloak identity
configuration. After restore, reconcile with the authoritative source files,
including incomplete indexing and changes since the backup.

The current backup design is:

* An optional backup export bind mount. Users may leave backups unconfigured,
  including for evaluation.
* A completed encrypted package published by atomic rename, with a versioned
  manifest and job status. The export folder can be the final destination or
  staging for a customer's dump-and-sweep job. RokoRAG cannot infer that an
  external job has copied it successfully. **The final backup destination must
  reside on separate hardware from the database host.**
* Full physical backups with streamed WAL. With TDE WAL encryption, use
  `pg_tde_basebackup --format=plain --wal-method=stream --encrypt-wal` into
  staging, then package and encrypt it. Do not rotate TDE keys during backup.
* A matching TDE keyring encrypted inside each new backup package using the
  same age public key. The raw keyring never enters plaintext disk staging.
  Keep the age private identity separately; it is not included in the package.
  Legacy backups still require their separately retained external keyring.
* Destructive, in-place restore while dependent services are stopped, followed
  by source reconciliation. PostgreSQL replays the included WAL for consistency;
  no ongoing archive or archive `restore_command` is part of this design.

Scheduling, export mounting, publication/status and retention use the replacement
export service. Windows Setup also supports replacement PCs with a package containing encrypted application credentials. Linux restore requires the original installation.
No Databasus migration or recovery compatibility is provided by this replacement.

## Planned implementation: Percona PostgreSQL with TDE

The deployment uses pinned Percona PostgreSQL 18.6 with pgvector and `pg_tde`
available. Swarm deployment enables TDE for fresh initialization before migrations
and dependent services start. No automatic reset or existing-data conversion is
provided. Raw Compose/image smoke tests do not perform Native-backed provisioning.
Backup encryption does not replace live-database encryption or source permissions.

### TDE startup and key lifecycle

Setup, update and repair use the existing Native application mTLS identity. A
stable `tde.installation_id` UUID is saved in installation state before the first
key request; re-pairing does not change it. Retain that state with installation
recovery records. The key bytes are stored under Native's `DatabaseTdeKeyring`
purpose, never in deployment JSON, environment variables or Swarm secrets.

For a fresh installation, the pinned Percona image generates its own keyring
format in an isolated helper. The helper's files live on the verified memory
mount and are removed afterward. Native must accept the store-once request
before persistent PostgreSQL initialization begins. An existing key is reused.
A missing key for an installation with data or a recorded successful key store
is an error: deployment never silently generates a replacement.

The host mount is `/run/rokorag/<stack>/tde`, created by a systemd mount unit
ordered before Docker. It is `tmpfs,noswap,nodev,nosuid,noexec`, limited to 128 MiB
to accommodate the temporary key-generation cluster; this is a ceiling, not a
reserved allocation. The directory is mode 0700; the runtime keyring is mode
0600 and owned by PostgreSQL's UID/GID 26 in the pinned image. Setup and key
delivery verify the actual filesystem and `noswap` option before writing keys.
Unsupported kernels/mount options fail setup, with no disk-backed fallback.
Host swap is neither disabled nor reconfigured.

Percona requires write access when registering a file provider. PostgreSQL
therefore mounts the protected RAM directory writable at `/run/rokorag-keys`;
only root and PostgreSQL's UID can access it. The existing database entrypoint
and initialization scripts configure TDE directly. WAL encryption, `tde_heap`
defaults, encryption enforcement and UTF-8 are verified before dependent services
start. There is no separate database initializer service.

The `rokorag-tde-<stack>.service` systemd service retrieves the key after each
host boot. It retries failed retrieval every five seconds; it never generates
keys. PostgreSQL refuses startup if the mount or key is missing. The mount must
exist before Docker starts so containers bind the correct filesystem even while
waiting for Native. A container restart reuses the host's in-memory keyring;
a host reboot loses it and requires Native connectivity again. A later Native
outage does not remove a key already loaded into memory.

Inspect `systemctl status rokorag-tde-<stack>.service` and its journal for key
retrieval failures. Repair pairing/connectivity and rerun deployment after a
provisioning failure. Interrupted database initialization can leave partial data;
development reset remains explicit. Never delete a working keyring or unmount its
filesystem while PostgreSQL runs. No automatic key rotation is included.
New backup exports preserve the matching keyring encrypted with the backup's
age public key; this does not replace the runtime Native key-retrieval service.

`noswap` protects the keyring filesystem, not every process-memory copy. Percona
manages its internal key memory; the retrieval process necessarily handles key
bytes in memory too. This design does not claim protection from host root,
process-memory inspection, hibernation or crash dumps. Keep these boundaries
distinct from the guarantee that our runtime keyring is not stored on disk.

`tests/test_tde.py` and `tests/test_tde_recovery.py` cover provisioning, retry,
missing-key and mount checks. With `RUN_TDE_BACKUP_TEST=1`, systemd unit syntax
and `tests/test_tde_swarm.py` exercise real Percona key generation, initialization,
migrations, UTF-8, encryption verification, restart and unavailable runtime keys
in isolated Docker resources. Host reboot and live Native access require separate
Linux/systemd acceptance testing.

A Windows administrator can list retained UUID/purpose pairs and timestamps
without exposing keys:

```powershell
& 'C:\Program Files\RokoRAG\Native\RokoRAG.Agent.Host.exe' --list-encryption-keys
```

This queries the running Native service's Windows account. Key export, deletion,
rotation and backup restore tooling are outside this implementation.

### Physical backup compatibility test

`tests/test_tde_backup.py` is an opt-in Docker test using the deployment's pinned
image and the existing age recovery-package helpers. From `server` in PowerShell:

```powershell
$env:RUN_TDE_BACKUP_TEST = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_tde_backup.py -q -s
```

The test creates isolated encrypted tables, vectors and an HNSW index, enables
WAL encryption, and takes a full streaming backup while a transaction remains
uncommitted. It prepares the `pg_tde` metadata before backup and keeps the external
file keyring outside the artifact. After destroying its source container and
volume, it decrypts and restores into independent test storage using only the
package and recovery kit. It checks missing-key failure, wrong-age-key rejection,
committed records, absence of the unfinished transaction, HNSW index use, and
persistence after restart. Test containers and volumes are removed on exit;
package files are kept in pytest's OS temporary directory, outside the workspace.

The compatibility run passed with Percona Server 18.6.1, `pg_tde` extension
version 2.2 and pgvector 0.8.6 from the pinned deployment image.

`pg_verifybackup -s -n` skips checksum verification and WAL parsing as required by
Percona's current limitations; successful restore is the substantive check. This
is a compatibility test on one Docker engine, not proof of recovery on a different
physical host, production key provisioning, complete encryption coverage, or
large-database backup/restore timing. UNLOGGED staging is not part of this test.

References: [encrypted-WAL base backup and restore](https://docs.percona.com/pg-tde/how-to/backup-wal-enabled.html)
and [verification limitations](https://docs.percona.com/pg-tde/index/tde-limitations.html).
Percona's [general WAL setup guidance](https://docs.percona.com/pg-tde/wal-encryption.html)
also states an archiving/recovery-tool support requirement. A passing test of the
self-contained backup path does not resolve that documentation discrepancy or
establish a vendor support guarantee.

## Legacy Databasus implementation (retired)

The following sections describe the former implementation. They are not current
deployment or operating instructions; Databasus is disabled by this release.

Databasus is currently deployed to protect the PostgreSQL cluster with encrypted physical
backups and continuous WAL. Manage it from **Dashboard > Backups** in a workstation
browser; the Linux server needs no GUI. The Console exposes setup, job progress,
backup-now, notification tests, recovery verification and recovery-key/package
controls. Its host service keeps job state outside application PostgreSQL.

## Implementation and acceptance status

The S3 and administrator-managed mount workflows, host management socket,
container mount guard, physical recovery verifier and encrypted-package plumbing
are implemented. **This is not yet the complete host-loss recovery feature.**
Windows Setup provides recovery, cutover and rollback for Windows exports. Replacement-server restore for Linux remains outstanding. Recovery-package creation needs a live Swarm
acceptance run, and remote S3/NFS/SMB/SSHFS acceptance is also outstanding.

Until the independent recovery path has been verified, readiness stays incomplete.
Do not treat passing unit tests, a healthy Databasus container or a recorded JSON
attestation as proof that an installation is protected. Existing operator evidence
is retained for compatibility but no longer determines readiness.

## Storage choices and responsibility

Supported managed choices are:

* **S3-compatible storage:** an HTTPS endpoint (or AWS), bucket, region, dedicated
  installation prefix and restricted credentials. TLS verification stays enabled.
* **Administrator-managed network mount:** a dedicated NFS, SMB or SSHFS filesystem
  mounted at `/var/lib/rokorag/installations/<stack>/backup-storage`. The page shows
  the exact path. Direct Databasus SFTP is deliberately excluded because version
  3.67.2 ignores SSH host-key verification.

The administrator owns network-mount authentication, encryption, trusted-server
verification, persistence across reboot and storage-side access controls. RokoRAG
neither mounts the remote server nor receives its SSH keys. Both the host backup
service and the Databasus account (UID/GID 999) need access to the dedicated
location; account for NFS root squashing and SMB ownership mapping.

Only this directory is bound into `/databasus-data/backups`. Databasus metadata
and its encryption key remain in the local persistent `databasus_data` volume.
The official digest-pinned Databasus image is retained; no custom image is needed.

RokoRAG checks the actual mount ID, filesystem type and enrolled source. A local
directory, changed source, read-only mount or missing mount is rejected. Host file
operations use an open directory descriptor tied to the validated filesystem.
A container-start guard repeats the identity check inside Databasus before its
normal entrypoint runs. Private bind propagation keeps that filesystem pinned
for the lifetime of a running task. It cannot fall through onto local disk when
the host unmounts the share. Monitoring reports a missing host mount as degraded.

Storage tests write random data, read and compare it, delete it and verify deletion.
Mount presence alone does not prove that storage is on another physical host;
that placement remains the administrator's responsibility.

## Browser setup

1. Open **Dashboard > Backups** over the managed HTTPS Console.
2. For an existing Databasus account, use **Connect an existing Databasus
   installation**. New instances receive an integration account automatically.
   Existing accounts requiring emailed MFA cannot currently support unattended
   integration; RokoRAG does not disable their MFA or reset their passwords.
3. Choose S3 or the prepared remote mount, enter the notification webhook and
   policy, and confirm the initial test and backup. Default policy: daily full
   backup at 02:00 UTC, hourly incrementals, continuous WAL, seven days of history.
   Databasus retains chains rather than durations; eight daily chains preserve the
   preceding base backup needed to cover the beginning of seven days.
4. Download the age recovery key and keep it independently of this host. Create
   a recovery package, then upload the key to verify decryption of the remote
   copy. The private key is not saved. An unverified key can be replaced if its
   download was lost; verified-key rotation is not yet supported.
5. Follow the first backup and isolated restore verification on the page.

Credentials are held in root-owned host state or Databasus, not in job-status
responses. The Console gets only a private Unix socket, never the Docker socket.
Unsafe browser operations require both administrator/CSRF validation and the
managed HTTPS gateway proof. Jobs survive closing the browser or restarting the
Console. Only one job runs at a time, serialized with deployment operations.

A pre-existing `rokorag_backup` role without this installation's ownership marker
is not overwritten. Automated adoption of that legacy role is still outstanding.
Existing local backup files/WAL queues block attachment of a new remote mount
rather than being hidden. Changing an enrolled destination requires a migration
workflow, which is not yet implemented.

## Monitoring and recovery verification

The host service polls once per minute. The page polls its recorded status every
15 seconds. Stale monitoring, policy drift, backup failures, missing storage,
low free disk space or unhealthy WAL prevent a Protected state. Recovery-point
lag warns after three minutes and degrades after five minutes.

The database drill runs initially, weekly and after a PostgreSQL image/policy
change, or through **Verify recovery now**. It inserts before/after markers,
waits for WAL archival, requests a Databasus physical restore set and verifies its
checksums. It restores into a separate labeled volume/container using the exact
running PostgreSQL image, with no network, published ports, queues or Native
connections. It checks the requested PITR boundary, database inventory and a
pgvector query. Container CPU, memory and process limits and an extraction budget
bound the test. Cleanup only removes resources carrying that job's label.

These checks demonstrate **database recovery**, not application sign-in/search
or complete server recovery. The five-minute RPO and four-hour RTO are measured
targets, not unconditional guarantees. External source files, queues, analytics
and model caches are outside the PostgreSQL backup.

## Recovery packages

The package contains a consistent cold snapshot of Databasus metadata and
`secret.key`, deployment settings/state, Swarm secrets, and available identity and
HTTPS configuration. It uses age public-key encryption and a versioned checksum
manifest. Packages use a dedicated `rokorag-recovery` namespace. Daily creation
and explicit creation read the uploaded ciphertext back and verify its checksum.
The initial key check actually decrypts the remote package. After key verification,
retention keeps the newest package from seven UTC days plus the latest package.

Creating the snapshot briefly pauses Databasus, not production PostgreSQL. A
persistent pause marker causes the host service to restart Databasus even after
an interrupted snapshot. Monitoring subsequently checks WAL catch-up. This path
still needs live Swarm and interrupted-operation acceptance before deployment.

## Developer checks

Run `./scriptrunner.ps1 -Category Backups`, or select **Backups** from the menu.
**All** includes it. GitHub CI has a `backup-recovery` job. Missing Docker or
unavailable pinned images fail the category rather than silently skipping it.

The category runs backup contracts/security tests and `../../../server/scripts/test_backups.py`.
That script creates disposable PostgreSQL/Databasus fixtures, checks rejection of
a missing remote mount, provisions the restricted role twice, takes a physical
backup and performs real PITR/pgvector recovery. Its backup destination is a
fixture volume: **it does not establish remote-storage or whole-host recovery
acceptance**. JSON evidence is saved under `.local/backup-tests` or the selected
pre-push report directory. No production stack is used.

For a source checkout, host commands need `uv sync --frozen --group backup-host`.
The Linux installer and its maintenance runtime install that dependency group.

Advanced Databasus administration remains on the existing HTTPS port (8445 by
default), protected by the Console administrator gateway and Databasus login.
The Console's main backup page uses its normal HTTPS address.
