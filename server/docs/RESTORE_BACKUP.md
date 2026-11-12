# Restore the existing database

Restore decrypts and validates the backup in a private staging directory, then
replaces the database in the existing PostgreSQL Docker volume. There is no new
data volume and no activation step. Changes made since the backup are lost.

Run from the release directory on the Linux Docker host with the original
settings, deployment state, Native pairing credentials, and access to the
original TDE key. Use the same PostgreSQL image/release as the backup. Do not
factory-reset the installation or delete its settings or keys.

Create a dedicated local ext4/XFS staging directory owned by root with mode 0700.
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
