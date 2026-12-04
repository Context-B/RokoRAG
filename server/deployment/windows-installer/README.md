# Build the Windows evaluation installer

For the repository-root build commands, target outputs, and signing options, see [Build a release](../../../docs/develop/developer-manual.md#build-a-release).

The signed setup bundle installs matching Windows Native and RokoRAG application
packages. Its native launcher installs any missing .NET runtimes, then opens the
WPF wizard in the evaluator's Windows session. The wizard uses the existing WSL
deployer and asks for Windows elevation when preparing the machine or Native.

## Uninstall from Windows

In **Settings → Apps → Installed apps**, choose **RokoRAG → Uninstall**.
Choose **Uninstall RokoRAG** to permanently remove this instance's administrator
accounts, settings, index, WSLC containers, and active and recovery disks.
A subsequent installation asks you to create a new administrator. Original
documents in watched folders and exported backups stay in place. Explicit
unattended uninstall performs the same cleanup. If cleanup stops, resolve the
reported problem and choose **Retry**.

After the Windows application is removed, Setup requests administrator
approval to check the machine-wide Native service. It removes the service,
its installed binaries, managed firewall settings, and the **RokoRAG Native
setup components** entry when the last verified consumer has gone. This also removes installation-owned Native identity, pairing material, and private keys. If another account or
standalone installation uses Native, Setup explains why Native remains. Setup
checks the installed executable and the service's active controller pairings.
On the last uninstall, leave the agent running so Setup can check its pairing
and clear its credentials. Setup stops the service automatically. If it fails
to stop within 60 seconds, Setup rechecks the service PID and executable path
before terminating the verified process.
Old release markers and firewall rules alone do not establish another consumer.
If ownership cannot be verified or removal fails, Setup reports incomplete
cleanup and offers **Retry**. If only the Native entry remains after an older
uninstall, open the updated installer. **Install RokoRAG** checks for unused
Native components, removes verified leftovers, and continues the fresh install
in the same window. Choose **Remove remaining Native components** for cleanup alone.

Updates, repairs, and rollback do not run deployment cleanup. For release
acceptance, install two successive cleanup-capable bundles on a disposable
Windows machine. Before upgrading, index a uniquely named file and record the
hash of a recovery disk. After successful upgrade, cancellation, injected
failure with rollback, reboot/resume, and repair, verify the file remains
searchable and the recorded recovery disk matches its hash. Uninstall from
Installed Apps and verify that the owned disks disappear and the volume regains
their allocated space. Reinstall, create a new administrator, and verify the
old credentials no longer work. Repeat using an installation upgraded from a
previous release. Check that watched originals and exported backups remain accessible.

## Build inputs

- The default build snapshots the current application and Native working trees,
  including Git-visible uncommitted changes. It runs the coordinated build,
  archives the locally built images, signs the Native archive for signed builds, and packages
  the two manifests produced by that invocation. It requires the coordinated
  build dependencies, including Docker and Go.
- Use PowerShell 7.4 or newer. Install the .NET 10 SDK, uv, and WiX 6.0.2. Add
  `WixToolset.BootstrapperApplications.wixext/6.0.2` and
  `WixToolset.Netfx.wixext/6.0.2` with `wix extension add -g`.
- Get the Windows x64 embeddable Python 3.13 ZIP and its published SHA-256 from
  [Python.org](https://www.python.org/downloads/windows/). The builder installs
  the helper's dependencies from the release lockfile with hash verification.
- Configure [Artifact Signing](../../build/README.md) for the Windows build.

Copy [windows-installer.example.json](../../build/windows-installer.example.json)
to `server/build/windows-installer.local.json` and set your Python
checksum, installer version, and WiX path. Relative input paths are resolved from
the configuration file. From the worktree root, rebuild with:

```powershell
.\server\build\build-windows-installer.ps1
```

The working-tree build writes two files to `server/build/dist`. Copy
`RokoRAG-Setup.exe` and the matching `RokoRAG-images-<version>.tar` into
the same folder on the target PC and launch the EXE. Leave the TAR there
until Setup finishes. The installer verifies it against the release manifest
and keeps a copy with the staged release for restarts and recovery.

The TAR contains RokoRAG-built images and upstream images modified by the
build. Setup pulls unmodified third-party images by digest from their upstream
registries. The target needs access to those registries. The Docker Hub mirror
on the build machine is optional.

To repackage a previously qualified release, explicitly pass
`-UsePreparedRelease` and set `NativeRelease` and `ApplicationRelease` to its
extracted directories. Automation supplying both release paths directly also
uses those prepared inputs.

Published releases with digest-pinned registry references use the same
installer and upgrade code. Those builds produce only the EXE.

The builder verifies the Microsoft .NET installers against release metadata and
their Authenticode signatures. Burn downloads the verified bytes when needed.
Open `server/build/dist/RokoRAG-Setup.exe` after a successful build. Each
successful rebuild replaces that file. The script prints the installer version
and full path. If the installer is running, close it before publishing a new copy.
Use `-UnsignedForTesting` for the separate `RokoRAG-Setup-unsigned-test.exe`.

Release automation can pass the build inputs explicitly and choose an output
folder with `-OutputDirectory`.

Open the bundle from File Explorer. Choose **Install** to set up the launcher,
then **Launch** to start the wizard. A direct launch from the source tree does
not have the release files the wizard needs.

If you choose **Run as administrator**, the first window explains that Setup
needs your signed-in Windows account. Choose **Reopen without administrator privileges** to open the same
installer on your desktop. Windows requests approval later for machine-wide
changes. If reopening fails, choose **Retry without administrator privileges** to try again.

For local rebuilds on the machine being upgraded, set `"UpgradeInstalledRelease": true`
and omit both explicit upgrade fields. The builder checks the active release's
manifest hash and builds a higher version for that upgrade.

Each configuration-based build reserves a new numeric MSI product version before
compilation. The configured version is a minimum. For example, successive builds
after `0.2.25` use `0.2.26` and `0.2.27`, even with unchanged source. The
bundle and both MSIs use that number. Failed builds consume their number.
Explicit `-Version` builds reserve the requested number or fail if it has already
been reached on that major/minor line.

Reservations are kept under `%LOCALAPPDATA%\RokoRAG\installer-build-versions`,
outside the checkout and `dist`. When multiple accounts or machines produce
installers for the same release line, set `ROKORAG_INSTALLER_VERSION_STORE` to
the same persistent shared directory on every builder. For the first build using
reservations, set the configured version above any previously distributed build
that is no longer present in the output folder.

One newer installer can upgrade an older coordinated Windows installation
directly across skipped versions. Setup verifies the installed and incoming
release files and uses the customer's actual active release for backup and
recovery. The incoming Native and server must agree on their communication
protocol. That protocol can change between installations.

Setup reads older Windows profiles in memory and validates the resulting settings
with the target schema and deployment plan. For a breaking profile change, append
the conversion for the preceding format to `WindowsProfileMigrations.Steps` and
update the target schema and planner together. Keep earlier conversions in the
new installer. Additive settings can use compatible defaults within a format.
Setup saves the preflighted profile after taking a recovery copy of the original.
The candidate runs pending database migrations before it opens access.

The optional build inputs `UpgradeFrom`
and `UpgradeFromManifest` identify a reference build for release qualification.
Customers can have a different source version or manifest.

To edit an installed version, reopen its bundle and choose **Change settings**, or open **RokoRAG Setup** from Start. The editor shows the saved WSL memory, processor count, pipeline count, device choices and concurrency, alongside the storage folder and Console address. **Cancel** discards edits. **Save changes** applies them and starts or restarts RokoRAG. Setup reports success after readiness checks pass.

Open the newer bundle and select **Quick Setup** to use saved settings or
**Advanced Setup** to change memory, processor count, and the GPUs used by Docling
and FastEmbed on the review page. Leave a GPU field blank to use CPU, or enter
a GPU UUID shown by `nvidia-smi -L`. If Setup lists running
Setup or Control windows, choose **Close windows and continue**. The running
deployment stays available during the incoming release checks. After Windows prepares
the packages, review recovery space and downtime. Choose **Back** to
return to the version summary or **Install update** to begin. If the PC
restarts during the update, reopen Setup and choose **Resume update**. The review
shows peak additional space on each drive for release staging, missing images,
the temporary import archive, and one rollback snapshot. Setup measures the
disk again after image import. The 10 GiB allowance for future index growth is
advisory during upgrades. Rollback copies the stopped snapshot directly over
the failed deployment. Setup retains the snapshot until the release is ready.
Machine-wide
Native recovery files remain under `%ProgramFiles%\RokoRAG\Native-Recovery`.
Keep them on the workstation while qualifying the update.

## Evaluation checks

For automatic public HTTPS choose **Let's Encrypt (Cloudflare DNS)** during
Advanced Setup or under **Change settings → Advanced HTTPS settings**. See the
[Windows DNS validation procedure](../../../docs/install/https.md#windows-wsl-containers).

To qualify certificate renewal, set `ROKORAG_TEST_ACME_SESSION` to the developer
WSLC session and run `pytest tests/test_windows_acme_live.py` from `server`.
The local CA issues short-lived certificates so the test can observe a new
leaf on the running listener, then recreate the container with its saved state.
For the public staging check, also set `ROKORAG_TEST_ACME_HOSTNAME`,
`ROKORAG_TEST_ACME_EMAIL`, `ROKORAG_TEST_ACME_ZONE_ID`,
`ROKORAG_TEST_ACME_TOKEN_FILE` and `ROKORAG_TEST_ACME_STAGING_ROOTS`
(a PEM trust bundle for Let's Encrypt staging). Use an authorized test zone.
For release acceptance, use Setup to issue one production certificate and
open the Console and sign-in page with normal Windows certificate validation.

Windows Setup provisions the services used by **Console → Chat clients**.
Create the Claude connection and configure its Cloudflare route in the Console.

The Windows deployment profile accepts independent `DOCLING_GPU_UUID` and
`FASTEMBED_GPU_UUID` settings. Leave a setting empty for CPU processing, or
use a complete GPU UUID from `nvidia-smi --query-gpu=name,uuid --format=csv`.
The release selects the corresponding image. WSL Containers 3.0.5 exposes all
adapters to a GPU-enabled container. CUDA selects the requested physical card
inside that container. Startup checks the UUID and runs a CUDA computation
before starting the service. The Windows NVIDIA driver supplies GPU access.

Use a clean Windows 11 x64 environment with virtualization. Begin with a standard
Windows account and approve elevation with a different administrator account.
Exercise a missing prerequisite and reboot, then sign in again as the original
evaluator. Verify that setup resumes, the chosen hostname or IPv4 address opens
the Console without a warning, and Setup and Control can close while RokoRAG
keeps running.

Run Start, Stop, and opt-in startup at sign-in. Repair a stopped Native service,
decline a certificate trust prompt, and decline a conflicting pairing. Verify
that the existing installation stays usable after each retry. Complete the
[installer acceptance checks](../../../docs/records/windows-installer-requirements.md#acceptance-checks)
before marking the installer ready for customer evaluation.

### Investigating a startup failure

If an earlier install migrated PostgreSQL and stopped before the Console became ready, reopen Setup with the saved storage and profile. Matching migration settings use the ordinary retry path. When the migration fingerprint changes, Setup shows the database volume and offers **Create recovery copy and continue**. Setup checks ownership and disk space, copies and verifies the stopped WSL disk, deployment state and profile, then starts the candidate in maintenance mode. After a failed startup it restores the incomplete installation. Copy diagnostics includes the migration fingerprints and the last incomplete candidate’s status.

An interrupted recovery appears when Setup reopens. Select **Resume update** to finish publication or restore the snapshot. Developers can exercise the guard and an offline database rollback using `dotnet run --project server/tests/windows-readiness -r win-x64 -- --incomplete-recovery`.

On the failed Install screen, choose **Copy diagnostics** or **Save diagnostics** before retrying. If Setup was closed, reopen it and choose **Copy previous startup diagnostics** on **Check this PC**. The report includes the opening screen decision, saved resources when available, and the failed container’s state, elapsed wait, final probe and redacted log excerpts. The guest memory measurement is Linux-visible RAM in KiB. A missing out-of-memory flag means WSLC did not supply a value. Setup retains the report after closing the session, until the next deployment starts.

For a small evaluation, use at least two logical processors and 12 GiB Windows RAM (6 GiB WSL). Allow 16 GiB or more depending on index size. On a 16 GiB host Setup defaults to 8 GiB WSL. Qualify both configurations with SigNoz running. Index a text file and PDF using the default watched-folder filter, search for a phrase from each, and find the corresponding worker logs in Console → Monitoring. Confirm administrator-only access and log persistence after restarting. Record corpus size, resulting index size, peak memory, container restarts and out-of-memory events before publishing sizing examples.

Developers can run `dotnet run --project server/tests/windows-readiness -r win-x64` from the repository root to exercise a failed probe in a disposable WSLC session. Append `-- --docling-release <application-release-directory>` to exercise the packaged CPU Docling image and a document conversion in isolation.

## Restore from backup

In RokoRAG Setup, select **Restore from backup** on the welcome page or under **Change settings**. Select the completed `.tar.age` export and the private age identity corresponding to the public recipient used for that export. Use the matching release and its image media. Keep the identity and package in independent storage.

On a replacement PC, choose storage and configure Windows file access and HTTPS through Setup. Setup initializes the local installation, verifies a rollback copy, and recovers the database with its original application credentials. Sign in to the recovered Console with an administrator account from the backup. New Windows exports contain encrypted application credentials for this purpose. Older exports require the original installation. A restore onto an existing installation checks its identity and asks for confirmation before replacing the database.

Keep enough local disk space for the private verification volume, a verified rollback copy of the stopped WSL disk and installation state, and the restored database. Setup reports storage failures before replacement. Reopen Setup and select **Resume recovery** after an interruption.

Setup checks the restored Windows folders through Native and reports paths that need attention. Fix drive mappings or permissions and re-enable affected watches in the Console. **Sync now** queues reachable active watches. **Later** resumes normal processing and schedules. Paused watches keep their reservations.

The physical recovery acceptance test uses disposable storage. On a Windows build host, set `RUN_TDE_BACKUP_TEST=1` and `ROKORAG_WINDOWS_RECOVERY_CONSOLE` to the locally built Console image tag, then run `pytest tests/test_tde_backup.py` from `server`. It removes the source database, imports the recovery images into a fresh two-core WSLC guest, opens the restored PostgreSQL cluster using the recovered key, and checks document and vector queries.

## Recover administrator sign-in

On the Windows machine that hosts the installation, open **Start → RokoRAG → RokoRAG** to open Control. If the deployment is stopped, choose **Start RokoRAG** and wait for **Running**. Choose **Recover administrator sign-in…**, approve the Windows administrator prompt, enter the local RokoRAG administrator username, and choose **Find account**. A different Windows administrator can supply credentials at the Windows prompt.

| Choose | What you need | Next sign-in |
| --- | --- | --- |
| **I lost my authenticator** | Your existing RokoRAG password | Select the lost device and enroll the replacement phone. |
| **I forgot my password** | Your enrolled authenticator | Enter and confirm a temporary password. Sign in with it and your authenticator, then choose a permanent password. |
| **I lost both** | Windows administrator approval | Enter and confirm a temporary password and select the lost device. Use the temporary password, choose a permanent one, and enroll the replacement phone. |

Review the username and selected changes before confirming. After recovery, open the Console and complete sign-in. If recovery is interrupted, reopen it for the same account and resume. If the password change could not be confirmed, enter a new temporary password. Other enrolled devices and role assignments are preserved. For a federated account, use your organization's identity provider. If Control reports a revoked maintenance credential, identity maintenance must be restored before Control can recover the account.

For release acceptance, run the recovery tests from the repository root:

```powershell
dotnet run --project server/tests/windows-identity-recovery -c Release
server/.venv/Scripts/python.exe server/tests/windows-identity-recovery/live.py --session rokorag
```

The live test starts a disposable loopback Keycloak container using the session's installed image. It exercises all three recovery choices and signs in again with a fresh browser session after each. On the packaged Windows VM, also cancel the Windows administrator prompt and verify that the original credentials still work. Then open Control as the installation owner, approve recovery using a different Windows administrator, and verify that the owner can sign in to the original installation.
