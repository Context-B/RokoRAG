<!-- doc: id=operate.restore-backup; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Restore a backup

Restoring replaces the installation's database with a backup, in place. Changes
made since the backup are lost. Application services stop during the restore.

The Linux restore command requires the **same installation**. It needs the original
settings, Native pairing and Native's database key. Rebuilding an installation
after losing the Linux host is not supported yet.

## Windows Setup

Open the matching RokoRAG Setup release and choose **Restore from backup**. On an installed PC this action is under **Change settings**. Select the exported package and matching private age identity. On a replacement PC, complete the storage, Native and HTTPS steps. New Windows exports carry the encrypted application credentials required to sign in using an administrator account from the backup. Earlier packages require the original installation.

On an installed PC, review the backup date, installation and destination before confirming **Replace database**. Setup preserves a rollback copy, verifies encrypted database reads and checks the recovered Console before publishing. After an interruption, reopen Setup and select **Resume recovery**.

Setup reports unavailable folders and checks the backup destination for write access and separation from indexing. Review the report and choose **Sync now** to queue reachable active watches, or **Later** to resume their normal schedules. Fix paths and permissions in the Console as needed.

## Restore the database

Each numbered step is one action, grouped into stages that end with a
**Checkpoint**.

### Before you start

- You are on the Linux host, with `sudo`, and the installation's settings and
  Native pairing are intact. Do not factory-reset the installation or delete its
  settings or keys first.
- The backup file (`backup-<installation>-<time>-<job>.tar.age`) is in the export
  folder or another path on the host, and it was made by the same RokoRAG release.
- You have the backup's age private key file, or its `AGE-SECRET-KEY-…` line.
- A local ext4 or XFS folder has room for the decrypted backup and the restored
  database, plus 10 GiB.
- People know the service will be unavailable during the restore.

### Stage 1: Choose the backup and key

1. **Linux host:** run `sudo /opt/rokorag/restore.sh`.
   - You should see: "Restore replaces the existing database and temporarily
     stops application services."
2. At **Private restore workspace**, press Enter for the suggested folder, or
   enter another local folder.
3. At **Backup number, p, or q**, enter the number of the backup to restore, or
   **p** to type a file path.
4. At **Private key: 1 = read a key file, 2 = paste the key, q = cancel**, choose
   **1** and give the key file's path, or **2** and paste only the
   `AGE-SECRET-KEY-…` line (input is hidden).
   - If decryption fails, choose **1** to try another key, **2** to choose another
     backup, or **q** to cancel. Nothing has stopped yet.

**Checkpoint:** the restore shows the database volume and the chosen backup and
asks you to confirm. Nothing has changed so far.

### Stage 2: Replace the database

5. Type `restore <stack>` exactly as shown (normally `restore rokorag`) and press
   Enter. This overwrites the existing database.
   - You should see: services stop, the backup restored and checked in a
     temporary container, then services started again.
   - If it fails: the application stays stopped and the database may already be
     replaced. Do not delete the database volume, settings or keys. See
     [If a restore fails](#if-a-restore-fails).

**Checkpoint:** the restore reports success and services are running again.

### Stage 3: Bring everything back in step

6. **Windows Native host:** restart the **RokoRAGNativeAgent** service, for
   example with `C:\Program Files\RokoRAG\restart.ps1` in PowerShell opened with
   **Run as administrator**. Closing a Native window is not enough.
7. **Console:** sign in, then run **Sync** on each watched folder (or wait for the
   next scheduled Sync). Files changed since the backup appear in search results
   only after Sync.
8. **Chat client:** search for a document you know, to confirm search works.

**Checkpoint:** you can sign in, Sync completes, and search returns results.

## If a restore fails

The application is left stopped, and there is no automatic rollback: the database
may already have been replaced. The stopped verification container and
`restore.json` beside the installation state hold diagnostics; decrypted
temporary files are removed. A failed record blocks another automatic attempt
until you have reviewed it and explicitly archived it.

If the database was restored but the final startup checks failed, run
`sudo /opt/rokorag/restore.sh --recheck`. It checks the recorded installation,
image and volume, then asks you to type `recheck <stack>` before verifying the
database and restarting services. It does not decrypt a backup or replace
files, and needs no private key; Native's database key is still required. Add
`--yes` for unattended use. A running verifier or a mismatched record blocks it.

## Unattended restore

Supply every input and explicit overwrite authorization:

```bash
sudo /opt/rokorag/restore.sh --package /backups/backup.tar.age --staging /var/lib/rokorag-restore/rokorag --identity-file /secure/backup-key.txt --yes
```

`--identity-file` reads a standard `age-keygen` file. Its path is visible but the
key is never printed. `--yes` skips only the overwrite confirmation, not any
validation. Without a terminal, missing inputs fail instead of prompting.
`restore.sh --help` lists all options and needs no `sudo`.

## Backups made by older releases

Backups now contain `recovery/tde.keyring.age`: the matching database encryption
keyring, encrypted with the same age key as the backup. Backups made before this
feature need their separately retained original keyring. Keep each `.tar.age`
file as one unit; it needs no companion key file or passphrase.

## How restore works

Restore decrypts the backup into the private workspace and validates the
archive, versions and capacity, and retrieves the database key from Native, all
before stopping anything. After you confirm, it records each service's replica
count, scales the application down, and replaces only the PostgreSQL data
directory in the existing volume. A temporary container checks database recovery,
key access, encrypted table reads and vector queries. On success PostgreSQL starts,
encryption is verified, and services return to their previous replica counts.
Services that were stopped before stay stopped. Do not let other tools restart
services during a restore.

Restore covers the PostgreSQL database only: not source documents, deployment
configuration or other services. The restore uses the key held by Native; it does
not overwrite Native's key with the copy inside the backup. Isolated tests prove
that a new backup and its age private key are enough to recover the database.
