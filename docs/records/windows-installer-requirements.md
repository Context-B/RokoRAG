# RokoRAG Windows installer requirements and UX brief

This brief covers FR-046, the guided Windows installer, and FR-047, guided HTTPS
certificate generation and trust. It is intended for installer engineers and
UI/UX designers. The checkout-based WSL Containers deployment is the starting
point. The graphical installer and its certificate trust flow require Windows
acceptance testing.

## Goal and first milestone

A customer downloads a signed MSI or `.exe`, follows a familiar Windows setup
wizard, and opens the RokoRAG Console over trusted HTTPS. From there, they can
sign in, add a folder they have permission to read, index a document, and retrieve
it. The evaluation runs on one Windows PC, with Native as a Windows service and
the RokoRAG application in WSL Containers.

Setup may require administrator approval and a reboot. After signing in to
Windows, the evaluator can start and stop RokoRAG. Unattended startup before
sign-in, host-loss recovery, and enterprise identity are separate milestones.
The coordinated upgrade milestone covers one qualified previous Windows wizard
release on the same PC. Claude and ChatGPT connections can be set up later in
the Console.

## Requirements

### Package and prerequisites

Today, `setup.ps1` checks Windows privileges and prepares Native. `setup.sh`
checks Linux prerequisites and deploys the application from a matching release.
The current WSL development path requires a checkout and developer tooling.

Provide one signed Windows package with compatible Native and RokoRAG components.
Check Windows compatibility, WSL Containers, virtualization, available disk
space, and the Console port. Explain what the user needs to do when setup cannot
proceed, and resume after a required reboot. The user can complete the evaluation
with the installer and a browser, without PowerShell, Docker Desktop, a separate
Linux host, or developer tools.

The evaluation targets Windows 11 x64 24H2 or later and Windows Server 2025
with Desktop Experience. A Hyper-V guest needs nested virtualization. The
candidate minimum is two logical processors, 16 GiB of Windows RAM and 30 GB
free on local storage. Allow more RAM for larger indexes and higher worker concurrency. Qualify this minimum on both OS families by installing,
indexing and retrieving a representative document on CPU. Record elapsed time,
peak memory and peak disk use. The existing 16-processor installation provides
the comparison point.

For fresh installs, assign half the guest processors rounded down, with a
minimum of two. Start from 8 GiB of WSL memory, or 16 GiB on hosts with at
least 48 GiB. Raise the allocation to fit the selected service reserve and
a 2,048 MiB PostgreSQL budget within the Windows host limit. Start with four file
pipelines, one parse and one embedding request. Raise both concurrency defaults
to two when WSL receives at least four processors and the larger profile fits. Advanced displays
the chosen values. Review, retries and upgrades preserve saved selections.

Warn when currently available RAM is below the WSL allocation. Estimate the
selected release's image, import, model and staging space per drive and show
any requirement above 30 GB. Check upgrade images and recovery space while the
installed release is still available.

### Storage and runtime

The existing setup paths save deployment settings. The WSL deployer uses a named
session, local storage, and an encrypted PostgreSQL database.

Suggest a storage location, show estimated disk use before installation, and let
the user choose another local drive. Put CPU and memory controls under advanced
settings. Allow the user to revise CPU and memory when retrying a saved setup
draft before WSL storage is initialized. Reuse the shared deployment profile and report progress while acquiring
images, initializing the encrypted database, and waiting for services to start.

### Native service and pairing

Today, `setup.ps1` configures the Native Windows service account, checks firewall
and service readiness, and issues a pairing code. Server setup uses the code to
establish trusted access. Native allows one active controller.

Install or detect Native, explain which Windows account reads files, and verify
that the service is ready. Use the existing trusted enrollment flow to pair on
the same PC without asking the customer to copy a code between terminals. Reuse
a matching pairing. If a different installation owns the pairing, explain which
connection would lose access and require explicit consent before replacing it.

During first-run setup, offer to update a recognized, signed Native service to
the bundled build. Preserve its Windows account, identity, and keys. The Native
update and the decision to replace an existing pairing require separate choices.

### Coordinated Windows upgrade

Offer Repair for the installed release and Update for its qualified successor.
Show the current and target versions, interruption to service, and estimated
backup space. Check signatures, required Windows components, available space,
and the exact images before stopping the running release.

Keep the previous executable payloads and verified recovery copies of the
deployment state, WSL storage, and Native state on the PC. Update Native using
the same service account and migrate the existing encrypted database. Keep the
Console address, HTTPS certificate, pairing, and application data. Verify the
candidate through local HTTPS before restoring access. Record the operation so
Setup can recover before committing or finish publishing after committing.

Qualification exercises a populated wizard deployment, an interrupted update,
a failed Native start, and a failed migration. Verify that recovery restores
search access and that blocked upgrades leave running services available.
Checkout-based installations and host-loss recovery are separate work.

### HTTPS and certificate trust

Windows Advanced Setup and the installed settings editor also offer automatic
Let's Encrypt certificates through Cloudflare DNS-01. Keep the zone-scoped
token private, retain the ACME state across restart and upgrade, and verify the
certificate served for the Console hostname. A failed change must restore the
previous working profile. Qualification includes serving a renewed certificate
without an application restart.

Linux setup and the WSL development deployer can generate certificates for a
configured address. The operator currently handles Windows browser trust as a
separate step.

When the user chooses **Generate a certificate for me** and there is no existing
certificate for this installation, ask for the hostname or IP address they will
use to open the Console. Suggest a usable address for the evaluation PC, validate
it, and generate a certificate that covers it. Explain why the installation's
local certificate authority needs to be trusted and guide the user through
approving that trust on the evaluation PC. Verify that the chosen URL opens in
the supported Windows browser without a certificate warning. Keep certificate
private keys in protected installation storage.

Use the same signed installer for **Simple** and **Advanced**. Simple is the
default and generates the evaluation certificate. Advanced also accepts a PEM
chain and key or a PFX, with an optional private CA bundle. Validate the
selected HTTPS address, certificate lifetime, trust chain, and matching key
before accepting the selection. Request explicit approval before adding a CA
to the current Windows user's trust store. In Control, preview a certificate
change and disclose the restart. If startup fails, recover the previous
certificate profile and restore service at the saved address.

### Local backup exports and restore

Windows backups start unconfigured. Console → Backup exports owns the Native
folder selection, public age recipient, schedule, retention and manual exports.
Validate write access as the delivering Windows identity. Reserve all configured
indexing subtrees, including paused watches, in both directions. Schedule only
after explicit opt-in. Stage PostgreSQL on a private WSL volume and publish each
encrypted package after checksum verification. Destination changes apply to
future jobs once active work and pending delivery have finished or been cancelled.

Windows Setup owns restore for both replacement PCs and existing deployments.
Verify the export, age identity, database recovery material, release and disk
space before stopping services. Existing installations require a matching
installation ID and explicit overwrite confirmation. For a replacement PC, use
a Windows export containing the original application sign-in credentials, enroll
Native locally, and store the recovered TDE key under its source installation ID.

Journal the offline snapshot and verify the recovered database and Console before
publication. Check configured paths through Native, including paused watches and
the export destination. Ask whether to sync reachable active watches now or later.
Qualification includes recovery with the original PC offline, sign-in, search,
an interrupted restore and rollback.

### First administrator and launch

Server setup creates the first Console administrator. Reruns reuse existing
administrator accounts and pairing.

Guide first administrator setup with protected credential entry and preserve
existing accounts. Enable **Open Console** when the application, identity
service, Native connection, and HTTPS checks pass. Show the verified address
and provide a Windows entry point to reopen, start, or stop RokoRAG.

### Progress and recovery

The existing scripts report checkpoints and can reuse saved state after some
failures.

Show the stage in progress, including during long downloads and service startup.
Explain failures in terms the evaluator can act on and make technical details
available separately. Resume interrupted setup from verified work. Retry and
repair preserve existing data, pairings, credentials, certificates, and indexed
files.

Keep setup decisions, validation, and errors in the active Setup or Control
window. Explain why administrator approval is needed before requesting it.
Keep Windows file pickers attached to Setup and use the taskbar to signal a
pending decision when Setup is in the background. Keyboard defaults must allow
users to cancel a consequential action without activating it.

## Acceptance checks

- **Clean install.** Someone unfamiliar with the deployment completes the
  installation on one representative Windows PC without a terminal. They open
  the Console without a certificate warning, sign in, index an authorized
  document, and retrieve it. A document outside Native's permissions stays
  inaccessible.
- **HTTPS.** Run setup with a hostname and with an IP address. Verify that the
  installer catches an unusable address or occupied port before deployment,
  explains how to resolve it, and checks the actual URL the customer will open.
- **Interrupted setup.** Exercise an unavailable prerequisite, a required reboot,
  a failed download, and a service startup failure. Verify that the wizard
  identifies the stage, offers a next action, and resumes safely.
- **Existing installation.** Rerun setup on a healthy installation and repair a
  stopped component. Verify that saved settings and protected state are
  preserved. Exercise a conflicting Native pairing and confirm that setup waits
  for the user's decision.

## Questions for the UI/UX proposal

Propose the screen sequence and sample copy for a normal install, an install that
requires a reboot, and repair of an existing installation. For each screen,
show what the installer detects automatically, what the user decides, and how
the user knows the stage succeeded. Explain the Windows file-access account and
certificate trust in plain language. Identify choices that belong under
**Advanced** and points where a customer might still need help.

## Repository references

- [UI/UX design proposal](windows-installer-ux-design.md)
- [Requirements Traceability Matrix](requirements-traceability.md)
- [Current installation guide](../install/install.md)
- [Installer acceptance scenarios](../develop/acceptance-scenarios.md)
- [WSL Containers development setup](../../server/deployment/windows/README.md)
