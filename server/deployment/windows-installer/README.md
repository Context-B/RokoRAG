# Build the Windows evaluation installer

The signed setup bundle installs matching Windows Native and RokoRAG application
packages. Its native launcher installs any missing .NET runtimes, then opens the
WPF wizard in the evaluator's Windows session. The wizard uses the existing WSL
deployer and asks for Windows elevation when preparing the machine or Native.

## Build inputs

- The default build snapshots the current application and Native working trees,
  including Git-visible uncommitted changes. It runs the coordinated build,
  publishes the images, signs the Native archive for signed builds, and packages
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

The default release build configuration uses the WSL loopback development
registry. Set `ReleaseBuildConfig` to use another coordinated registry build
configuration. To repackage a previously qualified release, explicitly pass
`-UsePreparedRelease` and set `NativeRelease` and `ApplicationRelease` to its
extracted directories. Automation supplying both release paths directly also
uses those prepared inputs.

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

Bundles built against the local development registry need access to that
registry at the address recorded in the release. The deployer verifies the
bundled registry certificate and trusts it for that endpoint within the WSL
session. Use a registry reachable by the evaluator's PC for customer builds.

For local rebuilds on the machine being upgraded, set `"UpgradeInstalledRelease": true`
and omit both explicit upgrade fields. The builder checks the active release's
manifest hash and advances the patch version when the configured version is
already installed. On a machine without an active release it uses the configured
version for a first installation.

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

Open the newer bundle and select **Quick Setup** to use saved settings or
**Advanced Setup** to change memory, processor count, and the GPUs used by Docling
and FastEmbed on the review page. Leave a GPU field blank to use CPU, or enter
a GPU UUID shown by `nvidia-smi -L`. If Setup lists running
programs, choose **Stop RokoRAG now** to continue. After Windows prepares
the packages, review recovery space and downtime. Choose **Back** to
return to the version summary or **Install update** to begin. If the PC
restarts during the update, reopen Setup and choose **Resume update**. Application
recovery files remain in the setup and WSL storage locations. Machine-wide
Native recovery files remain under `%ProgramFiles%\RokoRAG\Native-Recovery`.
Keep them on the workstation while qualifying the update.

## Evaluation checks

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
