<!-- doc: id=operate.lifecycle; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Start, stop, restart, reset and uninstall

Setup installs permanent commands on both machines. They use the saved
installation settings and never rerun the setup questions or install
prerequisites.

## Linux host

Run these with `sudo`:

| Command | What it does |
| --- | --- |
| `/opt/rokorag/stop.sh` | Saves each service's replica count and scales the application to zero. Data, images and the pairing are kept. Stopping again keeps the original counts. Certificate maintenance waits while stopped. |
| `/opt/rokorag/start.sh` | Restores the saved replica counts and waits until services are ready. It deploys no new images and does not ask for a pairing code. |
| `/opt/rokorag/restart.sh` | Restarts the running application services. |
| `/opt/rokorag/reset.sh` | **Permanently deletes this installation's Docker data**, after you type the installation-specific confirmation. Native keys are kept. |
| `/opt/rokorag/restore.sh` | Restores a backup; see [Restore the existing database](restore-backup.md). |

For example, `sudo /opt/rokorag/stop.sh` and later `sudo /opt/rokorag/start.sh`.

`start.sh` refuses to run when services are missing or have been replaced, rather
than guessing their configuration, and it never starts setup by itself. If the
stack was removed with `scripts/stop.py --mode remove`, redeploy it with
`scripts/deploy.py update --config <saved settings file>`. Missing credentials or
failed readiness need a repair: run server setup again.

### What reset keeps

Reset requires typing the exact `reset <stack>` confirmation and deletes the
installation's application data and local credentials. Exported backup files are
kept, and scheduling is disabled. Native keeps the installation's database
encryption key indefinitely. Before deleting anything, reset saves the old
installation ID, Native's public identity and the key purpose in
`retained-keys/<installation ID>.json` beside the installation state. Keep that
file: it contains no secret, but identifies the key needed to recover older
backups. A fresh setup afterwards uses a new installation ID and key.

Keycloak stores its realms, users and clients in the installation's PostgreSQL
volume. Reset removes that volume and clears the corresponding host maintenance
credential and bootstrap-account retirement record. The next setup provisions a
fresh Keycloak administrator and maintenance client.

If setup finds a missing key or ambiguous existing data, it stops without
replacing or deleting anything: restore Native access and rerun setup, or reset
explicitly.

## Windows Native host

In PowerShell opened with **Run as administrator**, in `C:\Program Files\RokoRAG`:

| Command | What it does |
| --- | --- |
| `.\stop.ps1`, `.\start.ps1`, `.\restart.ps1` | Stop, start or restart the `RokoRAGNativeAgent` Windows service. |
| `.\clear-configuration-and-restart.ps1` | Clears Native's in-memory storage configuration by restarting the service. Type `clear-configuration-and-restart` to confirm. File access is briefly interrupted while the paired app sends its saved configuration again. Pairing, encryption keys, application data and source files are preserved. |
| `.\reset.ps1` | Only explains that resetting the Docker installation happens on the Linux host. It never deletes Native's identity. |
| `.\uninstall.ps1` | Removes Native (see below). |

### Uninstall Native

After you confirm, `uninstall.ps1` removes the Native service, its installed
program files (including older release copies) and the firewall rules setup
created. It keeps Native's identity and keys, the pairing data, the runtime
account and the installer files, so you can reinstall later. It does not touch
the Linux installation or reset the pairing: it is an uninstall, not a factory
reset.
