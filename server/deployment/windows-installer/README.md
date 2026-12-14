# Build the Windows evaluation installer

For the repository-root build commands, target outputs, and signing options, see [Build a release](../../../docs/develop/developer-manual.md#build-a-release).

The signed setup bundle installs matching Windows Native and RokoRAG application
packages. Its native launcher installs any missing .NET runtimes, then opens the
WPF wizard in the evaluator's Windows session. The wizard uses the existing WSL
deployer and asks for Windows elevation when preparing the machine or Native.

## Uninstall from Windows

In **Settings → Apps → Installed apps**, choose **RokoRAG → Uninstall**.
For an older or interrupted installation, open the latest setup bundle and
choose **Uninstall**, or run `RokoRAG-Setup-<installer-version>.exe /uninstall`.
For a machine-registered deployment, another Windows user can start removal
and supply administrator credentials at the Windows prompt. A domain account
can approve removal if it has administrator rights on this PC. The installation
owner can be signed out. Unattended removal requires an elevated process.

For an older installation without machine registration, start uninstall from
the account that installed it. Setup remembers that account if another
administrator supplies the Windows credentials. If the legacy installation
uses custom disk storage, select its existing disk folder when prompted.
Both installation types use the same disk and profile cleanup after discovery.

Setup asks the deployment host to stop and checks that its disks are available
before deleting the active and recovery WSLC disks. This frees their allocated space without
mounting them or staging an update. The purge removes the accounts, index,
settings, installed releases, and the machine-wide Native service. Windows
requests administrator approval for machine components. Setup reports files
it could not remove. Reconnect an offline storage drive or close any process
holding a reported file and run the same bundle again.

Original documents in watched folders stay in place. Setup asks about exported
backups and defaults to keeping them. If you choose deletion, it also lets you
select external backup packages. Unattended uninstall keeps exported backups.
Run setup under the owning Windows account to maintain the installation.
In single-identity mode, consider a dedicated service account for Native file
access if the personal account selected at setup might become unavailable.

Updates, repairs, and rollback do not run deployment cleanup. For release
acceptance, install two successive cleanup-capable bundles on a disposable
Windows machine. Before upgrading, sign in as an existing administrator and
index a uniquely named file. Verify sign-in and search after a successful
upgrade, after a failure following migration, and after interrupting and
resuming rollback. Check the affected service volumes and confirm that the
upgrade created no recovery VHDX. Uninstall from
Installed Apps and verify that the owned disks disappear and the volume regains
their allocated space. Reinstall, create a new administrator, and verify the
old credentials no longer work. Repeat using an installation upgraded from a
previous release. Check that watched originals and exported backups remain accessible.

## Build inputs

- The default build snapshots the current application and Native working trees,
  including Git-visible uncommitted changes. It runs the coordinated build,
  publishes the locally built images, signs the Native archive for signed builds, and packages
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

Copy the Setup EXE to the target PC. Configure direct access to the image registries before launching Setup. See [developer registry setup and environment variables](../../../docs/develop/image-registries.md) for development workstation and VM instructions. Windows Setup pulls digest-pinned images into its WSLC session.

To repackage a previously qualified release, explicitly pass
`-UsePreparedRelease` and set `NativeRelease` and `ApplicationRelease` to its
extracted directories. Automation supplying both release paths directly also
uses those prepared inputs.

Published releases with digest-pinned registry references use the same
installer and upgrade code. Those builds produce only the EXE.

The builder verifies the Microsoft .NET installers against release metadata and
their Authenticode signatures. Burn downloads the verified bytes when needed.
Open `server/build/dist/RokoRAG-Setup-<installer-version>.exe` after a successful build. Each
successful rebuild replaces that file. The script prints the installer version
and full path. If the installer is running, close it before publishing a new copy.
Use `-UnsignedForTesting` for the separate `RokoRAG-Setup-<installer-version>-unsigned-test.exe`.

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
the packages, Review lists added, changed and removed services, changed migration
files, and whether the Native package changes. It estimates recovery space for
the whole installation. A single local inventory identifies installed images
that are still available. Setup checks changed or missing images before stopping
the deployment. It measures the recovery volumes together and checks their
size again after writers stop. Choose **Back** to
return to the version summary or **Install update** to begin. If Setup finds
active indexing runs, choose **Go back** to keep them running, or **Stop
indexing and upgrade** to cancel the listed runs. Setup releases unfinished
deliveries and preserves the ready queue. You can manually resume a stopped
run from **Indexing** after the upgrade.

After a restart or upgrade, open the Console to see the Dashboard. **Continue
setup** reopens unfinished first-index configuration. **Exit the wizard**
returns to the Dashboard and keeps saved choices. Starting the first full
index also opens the Dashboard, where **View indexing** shows the job.

If the PC
restarts during the update, reopen Setup and choose **Resume update**. The review
shows peak additional space on each drive for release staging, missing images,
and recovery of the installed data. Before migration,
Setup stops writers and archives the encrypted PostgreSQL volume and the other
installation-owned persistent volumes under the private Setup recovery directory.
It also saves the deployment profile and state. Rollback restores those archives
into the existing volumes and starts the previous release. Keep the recovery files
until Setup finishes. An unfinished operation started by an older installer must
be completed with that installer.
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

If an earlier install migrated PostgreSQL and stopped before the Console became ready, reopen Setup with the saved storage and profile. Matching migration settings use the ordinary retry path. When the migration fingerprint changes, Setup shows the database volume and offers **Create recovery copy and continue**. Setup checks ownership and disk space, archives and verifies the stopped persistent volumes, deployment state and profile, then starts the candidate in maintenance mode. After a failed startup it restores the incomplete installation. Copy diagnostics includes the migration fingerprints and the last incomplete candidate’s status.

An interrupted recovery appears when Setup reopens. Select **Resume update** to finish publication or restore the snapshot. Developers can exercise the guard and an offline database rollback using `dotnet run --project server/tests/windows-readiness -r win-x64 -- --incomplete-recovery`.

On the **RokoRAG is ready** screen, choose **Copy diagnostics** or **Save diagnostics** to export the setup report. Once Setup has prepared the image pull plan, the report lists each service under `Status.ImageReferences` with its resolved registry, repository and digest. This includes images already present in the local cache.

If a service or startup job is still pending after five minutes, Setup and Control show its name, elapsed time, and observed container state. Leave the window open. Startup continues automatically when the service is ready or the job finishes. A failed health check or an unexpected container exit still produces startup diagnostics.

On the failed Install screen, choose **Copy diagnostics** or **Save diagnostics** before retrying. If Setup was closed, reopen it and choose **Copy previous startup diagnostics** on **Check this PC**. The report includes the opening screen decision, saved resources when available, and the failed container’s state, elapsed wait, final probe and redacted log excerpts. The guest memory measurement is Linux-visible RAM in KiB. A missing out-of-memory flag means WSLC did not supply a value. Setup retains the report after closing the session, until the next deployment starts.

**Embedding memory budget (MiB)** accounts for local embedding in the shared WSL memory pool. New installations start at 2,048 MiB. Enter zero to budget for hosted embedding only. Existing installations initially show their previous embedding allowance. FastEmbed can use available RAM regardless of this planning value. We recommend 2,048 MiB or more for local embedding in production. Evaluation workloads can use less. Setup, Pipeline → Embedding and the first-index wizard warn below 2,048 MiB and show the estimated allowance for the configured workload. The operator can still select local or hosted embedding.

**PostgreSQL memory budget (MiB)** sets the database container limit. Setup shows the RAM remaining after budgeting for the selected services and guest overhead. The recommendation starts at one quarter of WSL RAM and is bounded by the remaining budget, with a production recommendation of 2,048 MiB or more. Evaluation workloads can use less. Entering a smaller value such as 884 MiB or exceeding the estimated remainder is allowed. Warnings describe the risk to PostgreSQL or the other services. Manual values are preserved while editing resources; choose **Use recommended budget** to restore automatic sizing.

The [WSLC memory qualification record](../../../docs/records/validation/wslc-postgres-memory.md) describes the reserve and the workload used to check it.

Saving the budget restarts RokoRAG. The PostgreSQL container limit and its PostgreSQL memory settings follow the same saved value. When upgrading from an older release, review the proposed budget and choose **Install update**. Choose **Back** to edit resources or **Cancel** to keep the installation as it was.

The budget uses the [PGTune mixed-workload rules for PostgreSQL 18 on Linux](https://github.com/le0pard/pgtune/blob/c95517f9d4f75fe1e3cb5712b0f3dffa1f6fb983/src/features/configuration/configurationSelectors.js). PostgreSQL uses one quarter for shared buffers. The planner assumes three quarters is available as cache. Maintenance memory is one sixteenth, capped at 8,192 MiB. Sort and hash operations use a base `work_mem` derived from the remaining budget divided by six times the sum of maximum connections and parallel workers, rounded down to whole MiB with a 4 MiB floor. PostgreSQL reads those limits again on each start. Query operations and background workers can consume memory concurrently. At an 8,192 MiB budget, 100 connections and eight parallel workers give 2,048 MiB shared buffers, a 6,144 MiB cache estimate, 512 MiB maintenance memory and 9 MiB work memory.


Developers can run `dotnet run --project server/tests/windows-readiness -r win-x64` from the repository root to exercise a failed probe in a disposable WSLC session. Append `-- --docling-release <application-release-directory>` to exercise the packaged CPU Docling image and a document conversion in isolation.

## Restore from backup

In RokoRAG Setup, select **Restore from backup** on the welcome page or under **Change settings**. Select the completed `.tar.age` export and the private age identity corresponding to the public recipient used for that export. Use the matching release and its image media. Keep the identity and package in independent storage.

On a replacement PC, choose storage and configure Windows file access and HTTPS through Setup. Setup initializes the local installation, verifies a rollback copy, and recovers the database with its original application credentials. Sign in to the recovered Console with an administrator account from the backup. New Windows exports contain encrypted application credentials for this purpose. Older exports require the original installation. A restore onto an existing installation checks its identity and asks for confirmation before replacing the database.

Keep enough local disk space for the private verification volume, verified archives of the stopped persistent volumes and installation state, and the restored database. Setup reports storage failures before replacement. Reopen Setup and select **Resume recovery** after an interruption.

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
