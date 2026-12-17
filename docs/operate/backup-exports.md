<!-- doc: id=operate.backup-exports; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Backups

RokoRAG can create encrypted full backups of its database every day and write
them to an export folder on the Linux host. You copy them from there to
independent storage. Backups are optional. To restore one, see
[Restore a backup](restore-backup.md).

## Windows installations

In **Console → Backup exports**, choose a Native file location and browse to the
Windows destination. A browseable root can contain both watched and backup
folders. For example, if `D:\Data\Documents` is watched, choose
`D:\Data\Backups`. A paused watch still reserves its folder and descendants.
The destination also cannot contain a watched folder.

Paste the public `age1…` recipient and save. Check the resolved Windows path,
then select **Back up now**. Enable the daily UTC schedule only if automatic
exports are wanted. The Windows deployment stages the database privately in WSL
and publishes a verified encrypted package with its matching recovery material.
Keep the private age identity separately. An interrupted delivery retries the
same package. Finish or cancel outstanding work before changing the destination.
Existing packages stay in the previous folder. Open the matching Windows Setup release and choose **Restore from backup** to recover a package.

## Set up backups on Linux

Each numbered step is one action, grouped into stages that end with a
**Checkpoint**.

### Before you start

- The Console **Dashboard** shows a **Backup exports** tile. If not, your account
  needs the Pipeline administrator role.
- You have a trusted computer with the `age` tools installed, and secure storage
  for a private key that is kept away from the server and the backups.
- You have a plan for copying finished backups to independent hardware. RokoRAG
  writes them to the export folder only.

### Stage 1: Check storage

1. **Console:** on the Dashboard, select **Backup exports**.
   - **1. Backup storage** should show **ready**, with the export folder and
     local staging folder chosen during server setup.
   - If it shows **needs attention**: fix the host storage it reports, then run
     server setup again on the Linux host. To use different folders, answer **y**
     to "Change saved backup paths?" in server setup.

**Checkpoint:** storage shows **ready**.

### Stage 2: Create an encryption key

2. **Trusted computer:** run `age-keygen -o rokorag-backup-key.txt`.
   - You should see: a line beginning `Public key: age1`.
3. **Trusted computer:** store `rokorag-backup-key.txt` securely, away from the
   server and the backups. It holds the private key that decrypts every backup;
   without it no backup can be restored. Never paste it into the Console or a
   chat.

**Checkpoint:** you have the public key (starting `age1`) and the private key
file is stored safely.

### Stage 3: Save backup settings

4. **Console:** under **2. Encryption key**, paste the public key into **Backup
   encryption public key**.
5. **Console:** under **3. Schedule and retention**, check **Run a backup
   automatically every day** for daily backups, set **Daily start time (UTC, not
   your local time)**, and choose how long to keep completed backups.
6. **Console:** check **Apply retention; I understand the separate key and
   off-host copy requirements**, then select **Save backup settings**.

**Checkpoint:** For daily backups, check that the heading reads **Scheduled backups are on**.
For manual backups only, check that the settings were saved and **scheduled backups are off**.

### Stage 4: Run the first backup

7. **Console:** under **Run a backup**, select **Back up now**.
   - You should see: progress update every few seconds, then **Backup completed
     successfully** with the exported file's path.
   - If it shows **Backup failed**: read the message; storage and capacity
     problems are reported there and under **1. Backup storage**.

**Checkpoint:** **Latest completed export** shows the new backup, and the page
says it includes encrypted TDE recovery material.

### Stage 5: Copy backups off the server and set up alerts

8. **Your copy job:** copy only completed `*.tar.age` files from the export folder
   to independent storage, and check each copy by checksum before relying on it.
   See [Copying backups off the host](#copying-backups-off-the-host-and-email-alerts).
9. **Console (optional):** open **4. Email alerts**, enter your mail server
   details, select **Save email settings**, then **Send test email**.

**Checkpoint:** a backup copy exists on independent storage, and, if configured,
the test email arrived.

Test a restore before you rely on backups, on a non-production installation if
possible.

## How backups work

Backups are optional for every installation. Setup provisions storage and Docker
bind mounts; the Console enables/disables backups and manages encryption,
scheduling, rollover, email notifications, and manual jobs. There is no required
CLI enrollment step.

An initial [offline database restore command](restore-backup.md) requires the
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

## Copying backups off the host, and email alerts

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
