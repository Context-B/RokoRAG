# Restore the existing database

New backups include `recovery/tde.keyring.age`, containing the matching TDE
keyring encrypted with the same age public key as the database package. Keep
the age private key separately: it decrypts both layers. The extra encryption
keeps the raw keyring out of plaintext packaging and restore staging files.
The authenticated manifest records the recovery format, keyring checksum,
installation identity, PostgreSQL image/version, and recovery instructions.

Backups created before this feature require their separately retained original
TDE keyring. Copy and retain each new `.tar.age` file as a unit; no companion
key file or new passphrase is required. New backups fail if Native and the live
PostgreSQL keyring disagree or the keyring changes during database backup.

This preserves recovery material, not a replacement-installation workflow.
The current restore still requires the original settings, Native pairing and
Native key access; it does not overwrite Native's key with the packaged key.
Isolated acceptance tests prove database recovery using only a new backup and
its age private key. Complete host-loss recovery remains unsupported.

If the database restored but final startup checks failed, run
`./restore.sh --recheck`. It checks the recorded installation, image and volume,
then asks permission to verify the existing database and restart services. It
does not decrypt a backup or replace database files. For unattended use, add
`--yes`; no age private key is needed. Original Native TDE access is still required.
A running verifier or mismatched record blocks recheck. Older failed records
are supported. Success marks the record completed; failure retains the phase and
error and attempts to leave services stopped. One-time migration/setup jobs remain
stopped and are excluded from persistent-service readiness checks.

Run `./restore.sh` from a release directory, or `/opt/rokorag/restore.sh` on an
installed host, for a guided walkthrough. It lists backups from the configured
export folder and offers a custom path, a private workspace, and either a key
file or hidden private-key paste. Enter `q` at selection prompts to cancel.
Use `./restore.sh --help` for all flags and examples; help needs no sudo or
installation configuration.

Terminal input errors can be retried without restarting the walkthrough. A bad
filename or key-file path repeats that prompt; invalid keys allow another attempt
or switching input method. If decryption fails, choose another key, another backup,
or cancel. The selected workspace is retained. Enter `q` or `cancel`, including
at hidden key input, or press Ctrl+C to cancel. No services stop during these
retries. Storage/capacity, compatibility and Native failures are not treated as
bad keys. Unattended runs fail immediately rather than prompting or retrying.

For unattended restore, supply all inputs and explicit overwrite authorization:

```bash
sudo ./restore.sh --package /backups/backup.tar.age \
  --staging /var/lib/rokorag-restore/rokorag \
  --identity-file /secure/backup-key.txt --yes
```

`--identity-file` reads a standard age-keygen file (comments plus exactly one
private identity). Its path is visible; the secret is never printed. `--yes`
skips only overwrite confirmation, not validation. Without a terminal, missing
inputs fail rather than prompting. The original Python command below supports
the same flags. Existing workspace permissions are validated, never changed;
a missing workspace is created privately on suitable local storage.

Restore decrypts and validates the backup in a private staging directory, then
replaces the database in the existing PostgreSQL Docker volume. There is no new
data volume and no activation step. Changes made since the backup are lost.

Run from the release directory on the Linux Docker host with the original
settings, deployment state, Native pairing credentials, and access to the
original TDE key. Use the same PostgreSQL image/release as the backup. Do not
factory-reset the installation or delete its settings or keys.

Use a dedicated local ext4/XFS staging directory owned by root with mode 0700.
Provide capacity for decrypted staging and the restored database with a 10 GiB
reserve. Enter the age private key at the hidden prompt, never in command-line
arguments. Paste only its AGE-SECRET-KEY-... line.

```bash
sudo .venv/bin/python -m scripts.restore_backup restore \
  --package /path/to/backup.tar.age --staging /path/to/private-restore-staging
```

Use --config for a nondefault original settings path. Before stopping services
or replacing data, the command decrypts and verifies the package, validates the
archive and version, checks capacity, and retrieves the TDE key from Native.
It displays the database volume and backup and requires typing `restore <stack>`.

After confirmation it records service replica counts, scales the stack down,
and waits for containers to stop. It replaces only the PostgreSQL data directory
in the existing volume. An isolated temporary container checks database recovery,
TDE key access, encrypted table reads and vector queries; empty vector tables
are allowed. On success it stops the verifier, starts PostgreSQL, verifies TDE,
and restores the previous service replica counts. Services previously stopped
stay stopped. External orchestration must not restart services during restore.

On failure the application is left stopped. The existing database may already
have been replaced: there is no automatic rollback. The stopped verification
container and restore.json beside installation state provide diagnostics.
Decrypted temporary staging is removed. Review a failed record before explicitly
archiving it and retrying; a failed record blocks another automatic attempt.
Do not delete the database volume, original deployment state, or TDE keys.

This restores PostgreSQL, not source documents, deployment configuration or
external services. It requires retained Native pairing; complete host-loss
recovery is not included. Validate login and application retrieval after restore.

After a successful restore or recheck, restart the Windows Native Agent service
so it loads the restored configuration. Closing and reopening the Native window
alone is not sufficient.

After restarting the Windows Native Agent service, run Sync to reconcile the
restored database with your current source files, or wait for the next scheduled
Sync if configured. Files changed since the backup may not be reflected in
search results until Sync finishes.
