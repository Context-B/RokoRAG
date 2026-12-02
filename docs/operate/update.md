<!-- doc: id=operate.update; audience=administrator; applies_to=Windows Native host, Linux host; reviewed=2026-11-26 -->
# Update to a new release

You update RokoRAG by running setup again from the new release on each host:
Windows first, then Linux. Settings, the Native pairing, indexed data, watched
folders, accounts and chat connections are kept.

Native and the Linux application must come from the same release. Linux setup
checks this and stops if they do not match.

<!-- assistant: task id goal.update. Confirm both release files come from the same release and that the user has taken a backup before stage 1. Search may be unavailable between stage 2 and the end of stage 3: say so. Answer N to every "change" question unless the user wants to change that setting. -->

**Before you start, check:**

- You have downloaded both files from the same new release: the Windows ZIP
  (`rokorag-native-<version>-win-x64.zip`) and the Linux TAR
  (`rokorag-docker-<version>-linux-amd64.tar`), with their `.sha256` files.
- You have a recent backup. See [Set up backups](backup-exports.md#set-up-backups);
  **Back up now** makes one. A backup can only be restored by the release that
  made it, and there is no supported downgrade.
- People know search may be unavailable until both hosts are updated.
- The Linux host can reach the container image registries.

## Stage 1: Check the downloads

1. **Windows Native host:** in PowerShell, run
   `Get-FileHash .\rokorag-native-<version>-win-x64.zip -Algorithm SHA256` and
   compare the result with the `.sha256` file.
2. **Linux host:** in the download folder, run
   `sha256sum -c rokorag-docker-<version>-linux-amd64.tar.sha256`.
   - You should see: `OK`.

**Checkpoint:** both checksums match.

## Stage 2: Update Native on Windows

3. **Windows Native host:** extract the ZIP to a new, empty folder.
4. Open PowerShell with **Run as administrator** in that folder and run
   `.\setup.ps1`.
5. Answer the questions as you did at installation, keeping the same **Windows
   runtime account**.
   - You should see: "Verifying and starting Native" and then "Native is
     ready."
   - If you see a warning that audit readiness requires administrator attention:
     see [Security audit](audit.md#check-and-repair-audit-recording), then run
     setup again.
6. At "URL that the Linux app uses to access this machine", answer
   **Change this URL? [y/N]** with **N**, and **Issue a new pairing token?
   [y/N]** with **N**. The existing pairing is kept.

**Checkpoint:** "Windows installation is ready." No pairing code is needed.

## Stage 3: Update the Linux application

7. **Linux host:** extract the TAR to a new, empty folder:

   ```bash
   mkdir rokorag-<version>
   tar -xf rokorag-docker-<version>-linux-amd64.tar -C rokorag-<version>
   cd rokorag-<version>
   ```

8. Run `sudo ./setup.sh`.
9. Setup shows your saved choices. Answer **N** to each question that asks
   whether to change them, for example **Change HTTPS/SSL settings? [y/N]**,
   unless you mean to change that setting.
10. When setup shows the Native server and pairing status, choose
    **1. Verify connection / retry**.
    - If you see "Native version … is incompatible with Docker release …":
      Native on Windows is from a different release. Complete Stage 2 with the
      matching ZIP, then choose **1** again.
11. At "Ready to deploy", answer **Continue? [Y/N]** with **Y**. Setup fetches
    the new images and updates the services. This can take a while.

**Checkpoint:** "RokoRAG Linux setup complete. Native access, application
services, Native certificate renewal timer, and Console URL verified."

## Stage 4: Check the installation

12. **Workstation:** sign in to the Console.
    - If you are asked to sign in again: this is expected after some updates.
13. Search from a chat client.

**Checkpoint:** the Console **Dashboard** opens and search returns results.

Keep both downloaded files: you need them to rerun setup or repair this release.
The extracted folders can be deleted.

## If something goes wrong

- **Linux setup cannot connect to Native:** see
  [If setup cannot connect to Native](native-pairing.md#if-setup-cannot-connect-to-native).
  Updating never needs a new pairing code unless Native was reinstalled.
- **Setup stops part-way:** fix the reported problem and run `sudo ./setup.sh`
  again from the same folder. It continues from saved state.
- **Do not** delete Docker volumes, `/var/lib/rokorag` or
  `C:\ProgramData\RokoRAG\WinAgent` to fix an update.

## Options

- **Image mirror:** setup reuses a saved `--image-repository-prefix`. See
  [Install images from another registry or mirror](../install/install.md#install-images-from-another-registry-or-mirror).
- **Release notes:** read the release's notes before updating. They describe
  changes that need action, such as a one-time administrator selection; setup
  asks for these interactively, so do not run it with `--yes` during an update.
