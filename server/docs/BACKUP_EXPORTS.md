# Backup export storage and operations

Backups are optional for every installation. Setup provisions storage and Docker
bind mounts; the Console enables/disables backups and manages encryption,
scheduling, rollover, email notifications, and manual jobs. There is no required
CLI enrollment step.

An initial [offline database restore command](RESTORE_BACKUP.md) requires the
original settings and Native pairing. New packages include their matching TDE
keyring, encrypted inside the backup with the same age public key. Retain the
age private identity separately; it decrypts both layers. Older packages still
require their separately retained TDE keyring. Replacement-installation recovery,
continuous WAL archiving, PITR, and Native delivery remain deferred. A completed
export is not proof of verified disaster recovery for your installation.

## Choose host paths during setup

Setup offers two defaults, both configurable:

| Purpose | Default host directory | Requirement |
| --- | --- | --- |
| Staging | `/var/lib/rokorag-backups/<stack>/staging` | Local ext4/XFS |
| Exports | `/var/lib/rokorag-backups/<stack>/exports` | Local ext4/XFS or existing CIFS/NFS mount |

For example, use `/srv/rokorag-staging` and `/mnt/company-backups/rokorag`.
These are Linux host paths, not container paths. Only staging is bind-mounted
into PostgreSQL, at `/run/rokorag-backup-export`. The host export service writes
directly to the selected export directory. No second host bind mount is needed.

Settings are saved as:

```json
"backup_storage": {
  "staging_path": "/srv/rokorag-staging",
  "export_path": "/mnt/company-backups/rokorag"
}
```

Interactive setup offers existing values and allows changes. Unattended setup
uses saved values or the defaults. Repeated setup preserves policy, enabled
state, credentials and existing exports. Relocation does not move old packages;
finish or cancel pending delivery before changing paths. A changed backing
filesystem at the same configured path is not automatically adopted.

Administrators provision disks, remote mounts, share credentials and mount boot
ordering. Custom export directories must already exist. Use a dedicated export
directory with write/read/rename/delete permissions for the host service. Do not
make it publicly writable. Network mount identity is recorded to prevent a
missing share from silently falling back to its underlying local directory.

Setup validates the paths, creates private local staging, enrolls the destination,
and probes file write, synchronization, read-back, rename and cleanup. It does
not format disks, mount network shares or change remote directory ownership.
Staging is root-owned, with PostgreSQL-owned per-job directories and a root-only
`.pending` directory for encrypted packages. Paths must be absolute, nonoverlapping,
and outside application/database/system directories; symlinks are rejected.

Unsuitable or unavailable backup storage produces an installation warning and
an actionable Console status. It does not block application use. An unusable
staging bind is omitted from deployment. Restore storage and rerun setup to
repair enrollment and Docker mounts; do not alter backing mounts during jobs.

CIFS/NFS availability and durability depend on the server and mount settings.
The destination must support the publication probe. Passing the probe is not
proof of server-side redundancy or power-loss behavior. Real share acceptance
must be performed for your environment; mocked filesystem tests are insufficient.

## Enable and manage in the Console

Open **Backup exports** on the dashboard. The page shows both paths, readiness,
local and destination capacity, job history, pending delivery and failure details.
Provide an age X25519 public recipient (`age1...`) generated on a trusted system.
Keep its private identity separately. Each new backup captures the keyring from
the protected runtime mount, checks it against Native and PostgreSQL's mount,
and checks it again after the physical copy. A mismatch or change fails the job
without publishing completed output. The Console identifies whether the latest
completed backup includes recovery material. Recipient rotation is deferred to
recovery lifecycle tooling.

Default schedule is 02:00 UTC, retaining seven completed destination packages.
One missed scheduled run is caught up after downtime. Jobs are serialized with
installation maintenance. Disabling scheduling does not delete existing packages
or abandon a pending transfer. The Console can save disabled policy while
storage is unavailable; enabling or starting a job requires ready storage.

## Transfer and failure behavior

PostgreSQL creates a full plain-directory backup with encrypted streamed WAL in
local staging. RokoRAG packages and encrypts it locally before contacting the
export destination. Plaintext working files never reach remote storage.

The keyring member, `recovery/tde.keyring.age`, is encrypted directly from memory
before entering disk staging. It stays encrypted even in temporary plaintext
package archives. Its checksum and recovery format are included in the outer
authenticated manifest, alongside the installation identity and PostgreSQL
image/version. Copy and retain the single `.tar.age` file as a unit. The age
private identity is never included. The exporter does not need that private key;
isolated recovery testing establishes compatibility, rather than decrypting
every production export automatically.

Physical verification uses `pg_verifybackup -s -n` for encrypted WAL, with a
narrow `--ignore=pg_tde/wal_keys` exception: streamed backup WAL-key metadata can
have a different size from the source manifest after server restarts. The file
must still be present, nonempty and not a symlink, and remains in the encrypted
package. Other file-size checks remain enabled. This does not validate the
contents of that key file or replay WAL; isolated restore testing covers this
compatibility case, and customers still need recovery testing for their data.

The destination worker copies to a unique dot-prefixed `.partial` file, verifies
size and SHA-256 by reading it back, synchronizes it, then renames it to:

`backup-<installation-uuid>-<UTC timestamp>-<job-id>.tar.age`

Publication is on the destination filesystem; there is no cross-filesystem
rename. A retry reconciles an existing final file by checksum and never replaces
a conflicting completed file. Interrupted copies restart from the local encrypted
package. Successful publication is acknowledged before that local package is removed.

One pending local package is retained on delivery failure. Delivery is retried
every five minutes; new database backups pause until it succeeds or an administrator
explicitly cancels it in the Console. Cancellation removes the pending local
copy, not completed remote packages. A remote partial file may need administrator
cleanup if the destination was unavailable during cancellation.

If the host stops between completing local encryption and saving the delivery
record, the encrypted file is preserved and further backups are blocked. Inspect
the staging `.pending` directory on the host and recover or move that file to
safe storage before retrying. Unrecorded files are never silently deleted.

Remote operations run in a separate process so blocked filesystem I/O does not
freeze the Console. Probes have a 30-second timeout and transfers a 24-hour limit.
A timed-out worker is terminated, but Linux uninterruptible I/O may prevent its
immediate exit. The service records it and refuses overlapping remote operations
until it exits. Restore the mount/server; do not start competing manual exports.

## Capacity and rollover

Staging and destination are monitored separately every five minutes, including
when schedules are disabled. Local creation preflight budgets approximately five
times the larger of database size and previous package size, plus 1 GiB, above
the reserve. Checks continue during backup and packaging. Delivery budgets an
additional ciphertext copy at the destination. When both paths share a filesystem,
these checks use the same actual free space, including retained exports and the
pending local package. WAL growth means estimates are not guarantees.

The default reserve for each filesystem is the greater of 10 GiB or 10 percent
of its capacity. Administrators can adjust it. Destination rollover supports:

- Count: retain the latest N completed packages.
- Age: expire packages older than N days.
- Manual: no automatic expiration.

The separate space-driven rollover option defaults off. When enabled, older
completed packages can be deleted to make room before delivery, regardless of
age/count expiration. The newest completed destination package and the pending
local package are preserved. Only recognized files for the current installation
UUID are eligible; unrelated files, links and previous installations are retained.

## Email and customer sweep responsibilities

Configure SMTP sender, recipients and validated TLS in the Console, then send a
test email. Email is optional; its absence is visible. Storage, backup, transfer,
capacity and overdue-export failures generate persistent Console alerts and
configured emails, with daily unresolved reminders and recovery notices. Email
failure never changes a completed export into a failed backup. Enabled exports
are overdue after 26 hours without a successful export, even if a newer local
package is awaiting transfer.

Customers should collect only final `*.tar.age` package names, ignoring dotfiles,
partials and staging. Copy to independent hardware and verify a durable destination
copy by checksum before deleting the source. Monitor sweep failures and the age
of the newest verified off-host copy independently. Prefer versioned or immutable
retention and least-privilege credentials, with decryption keys kept separately.
Local rollover cannot know whether a sweep succeeded. Handle files concurrently
removed by rollover as a retry/re-enumeration case, not as a successful copy.

## Diagnostics and validation

The service is `rokorag-exports-<stack>.service`. Inspect its status and journal
with `systemctl status` and `journalctl -u`. The optional host CLI remains available
from the installed maintenance runtime for status, policy and diagnostics:

```bash
sudo .venv/bin/python -m scripts.backup_exports status
```

Use `--config` for a nondefault settings file. Normal setup does not require the
`provision-storage` CLI action. Factory reset preserves exported files and disables
scheduling; pending work and old installation identities require explicit review.

Tests cover publication, checksum reconciliation, missing mount fallback,
interrupted transfer, blocked-worker exclusion, policy and authorization.
`tests/test_tde_backup.py` validates an encrypted package with separate test keys
against isolated PostgreSQL storage. For actual remote filesystem acceptance,
set `ROKORAG_TEST_CIFS_EXPORT` or `ROKORAG_TEST_NFS_EXPORT` to a dedicated empty
mounted test directory and run `tests/test_export_delivery.py` on Linux. Never
point acceptance tests at a production export directory.
