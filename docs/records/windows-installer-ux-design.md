# RokoRAG Windows installer: UI/UX design proposal

This proposal answers the questions in the
[Windows installer requirements and UX brief](windows-installer-requirements.md)
(FR-046, FR-047). It describes the screens, sample copy and behaviour of a guided
Windows installer that replaces `setup.ps1` and `setup.sh` on a single Windows
PC: Native as a Windows service, the RokoRAG application in WSL Containers, and
the Console over trusted HTTPS.

The brief's first milestone is an evaluation, but the same installer also sets up
production installations. Choices a production installation depends on, such as
where the HTTPS certificate comes from, are therefore on the main path, not under
**Advanced**. Options that suit an evaluation are labelled "(best for
evaluation)" instead of being chosen silently.

It is written for installer engineers and UI/UX designers to review. Sample copy
is final-draft wording; values in angle brackets (`<installation>`) and example
addresses are placeholders. Points that depend on engineering facts not yet
settled are collected in [Open questions](#open-questions-for-engineering).

## Contents

- [Design principles](#design-principles)
- [Package, shell and elevation](#package-shell-and-elevation)
- [Wizard frame](#wizard-frame)
- [Flow overview](#flow-overview)
- [Normal install](#normal-install)
- [Install that requires a reboot](#install-that-requires-a-reboot)
- [Repair an existing installation](#repair-an-existing-installation)
- [Failures and recovery](#failures-and-recovery)
- [Plain-language explanations](#plain-language-explanations)
- [Advanced settings](#advanced-settings)
- [After setup: RokoRAG Control](#after-setup-rokorag-control)
- [Where a customer may still need help](#where-a-customer-may-still-need-help)
- [Acceptance check mapping](#acceptance-check-mapping)
- [Open questions for engineering](#open-questions-for-engineering)

## Design principles

1. **Ask everything first, then run unattended.** Every decision, including the
   first administrator and the certificate trust approval, happens before the
   long download and startup work. After the trust approval the evaluator is
   told they can step away.
2. **Detect, suggest, confirm.** The installer proposes a working value for
   every choice (storage drive, account, address, port) and explains why. The
   user only types when they disagree.
3. **Three kinds of check result, never just red and green.** *Ready*, *Setup
   will take care of this*, and *You need to do something*. Only the third
   blocks progress, and it always says what to do.
4. **Every stage proves itself.** A stage is marked done only after a
   verification (service answers, pairing confirmed, URL opens with the system
   certificate chain), not after a command returns.
5. **Nothing destructive without a named consequence.** Replacing a Native
   pairing, deleting data or changing the address each name what stops working
   and require an explicit action. Setup never decides these on a timeout.
6. **Rerun is always safe.** Running the installer again resumes, repairs or
   reports health. It never repeats verified work or replaces protected state.
7. **Plain words on the surface, detail one click away.** Screens use the names
   in [Terms](../reference/terms.md) and avoid WSL, Swarm, container and gRPC
   jargon. **Show details** reveals the technical record for support.
8. **One installer for evaluation and production.** **Advanced** holds tuning
   and rare network setups only. A choice that differs between an evaluation and
   a production installation is asked on the main path, with the evaluation
   option labelled, and is not preselected on a first install.

## Package, shell and elevation

**Recommendation: a signed `.exe` setup bundle with a custom WPF wizard, chaining
signed MSI packages.** For example, a WiX Burn bundle with a managed bootstrapper
application on .NET 10, matching the Native stack.

An MSI with standard dialogs alone is a poor fit for this installer:

- Image downloads, encrypted database initialization and service startup take
  minutes and need live, resumable progress. Long network work inside MSI
  custom actions fights MSI transactions, rollback and timeouts.
- Native and its firewall rules are per-machine and need elevation, while the
  WSL Containers session and its state under the user's local application data
  belong to the signed-in user. The wizard must run **unelevated** as that user
  and hand only per-machine work to an elevated engine. Otherwise a standard user
  who approves with an administrator's credentials would get the session, the
  state and the default Native account of the wrong person.
- Resuming after a reboot, with the wizard reopening at the right screen, is a
  bundle feature.

Packages inside the bundle:

| Package | Scope | Contents |
| --- | --- | --- |
| Native MSI | Per-machine, elevated | Native service, firewall rules, helpers, Start menu entries |
| RokoRAG application payload | Per-user | Windows deployer, release stack and image catalog, bundled images, RokoRAG Control |

**Microsoft runtimes are fetched, not shipped.** The setup file contains no copy
of .NET or WSL Containers. A copy packed into the setup file is frozen on the day
the release is built: a security flaw found later would keep being installed for
as long as that setup file is used. Instead, when an update is needed, setup
downloads the current release from Microsoft at install time, so every
installation gets the patch level Microsoft offers that day. For the same reason,
Native and the deployer stay framework-dependent rather than self-contained:
a self-contained build carries its own frozen copy of .NET.

| Prerequisite | Scope | Source |
| --- | --- | --- |
| .NET 10 runtime | Per-machine, elevated | Latest .NET 10 release in Microsoft's release metadata, as `setup.ps1` does today |
| WSL Containers, and the Windows features it needs | Per-machine, elevated | Microsoft's current release (channel to be confirmed, see open questions); may require restart |

Configuration (certificate, pairing, deployment, administrator) runs after the
packages, driven by the wizard, as resumable stages with a saved checkpoint
record. MSIs are the servicing and uninstall unit; they are not supported
standalone in the first milestone.

Visual style: Windows 11 Fluent (the WPF Fluent theme), follows the system light
or dark mode, fixed 800 x 600 window that scales to 200 % and works in high
contrast. All status uses an icon and text, never colour alone. Every control has
an accessible name, and the whole wizard is operable from the keyboard. Strings
are externalized for localization; English is the first language.

## Wizard frame

Every screen shares one frame. The stage rail shows where the user is and what
has been verified.

```text
+---------------------------------------------------------------------------+
| RokoRAG Setup                                                       _  X  |
+------------------+--------------------------------------------------------+
|                  |                                                        |
|  (v) Check PC    |  <Screen title>                                        |
|  (>) Settings    |  <One-sentence purpose>                                |
|      Storage     |                                                        |
|      File access |  <Content>                                             |
|      Certificate |                                                        |
|      Admin       |                                                        |
|  ( ) Install     |                                                        |
|  ( ) Finish      |                                                        |
|                  |                                                        |
|  Get help        |  [Advanced...]                                         |
+------------------+--------------------------------------------------------+
|  Show details                               [ Back ]  [ Next ]  [ Cancel ] |
+---------------------------------------------------------------------------+
```

- Rail markers: `(v)` verified, `(>)` current, `( )` not started, `(!)` needs
  attention.
- **Get help** opens the matching section of the installation guide in the
  browser, and offers **Save diagnostics** (a ZIP of setup logs with secrets
  removed).
- **Show details** expands a panel with the technical record of the current
  screen: detected values, commands, exit codes and log location.
- **Cancel** always explains what is kept: "Stop setup? Finished steps are kept,
  and setup continues from here next time. Nothing is deleted."

## Flow overview

```mermaid
flowchart TD
    A[Run RokoRAG-Setup.exe] --> B{Existing installation<br/>or saved progress?}
    B -- none --> W[Welcome]
    B -- interrupted setup --> R[Welcome back: resume]
    B -- installed --> M[Maintenance: status and Repair]
    W --> C[Check this PC]
    C -- restart needed --> RB[Restart required] --> RS[Restart, sign in] --> R
    C -- action needed --> X[Explain and Check again]
    X --> C
    C -- ready --> S1[Storage] --> S2[File access account] --> S3[HTTPS certificate] --> S3a[Certificate details and Console address] --> S4[First administrator]
    S4 --> SUM[Ready to install]
    SUM --> I[Installing]
    I -- Native paired elsewhere --> PC[Pairing conflict: wait for decision]
    PC --> I
    I -- failure --> F[Failure: what to do, Retry]
    F --> I
    I --> D[RokoRAG is ready: Open Console]
    R --> I
    M --> MR[Repairing] --> D
```

## Normal install

Each screen lists what the installer **detects** automatically, what the user
**decides**, and how the user **knows it worked**.

### N1. Welcome

```text
Set up RokoRAG on this PC

RokoRAG lets you search your own documents, and connect AI assistants such as
Claude and ChatGPT to them, while Windows permissions decide who can read what.

Setup installs everything on this PC:
  - Native, a Windows service that reads your files and checks permissions
  - The RokoRAG application, which runs in WSL Containers
  - The RokoRAG Console, a secure website for managing it

You'll need:
  - Administrator approval on this PC
  - About <NN> GB of free disk space
  - An authenticator app on your phone, for signing in to the Console
  - Internet access while setup downloads RokoRAG, and current .NET and WSL
    Containers updates from Microsoft when this PC needs them
  - For a production installation: your organization's certificate file, or a
    public DNS name for this PC. To try RokoRAG, setup can create a certificate.

Setup may need to restart your PC once. It continues automatically when you
sign in again.

[x] I accept the license terms (View)                       [ Next ]
```

- **Detects:** release version and signature (shown under **Show details**);
  whether an installation or interrupted setup exists, which routes to
  [R1](#r1-welcome-back) or [M1](#m1-rokorag-is-already-installed) instead.
- **Decides:** accept the license.
- **Knows it worked:** **Next** is enabled.

### N2. Check this PC

Checks run as soon as the screen opens, each row updating in place. **Check
again** reruns them.

```text
Checking this PC

  (v) Windows 11 Pro, 64-bit                                  Ready
  (v) Virtualization is turned on                             Ready
  (~) WSL 2.9.1 found, 3.0.5 needed                  Setup will update it
  (~) .NET 10 runtime 10.0.1 found, 10.0.4 needed    Setup will update it
  (v) Disk space: 312 GB free on C:                            Ready
  (v) Memory: 32 GB                                           Ready
  (!) Port 443 is reserved by Windows      Setup will use port 9443 instead
  (v) Internet access to the RokoRAG download servers         Ready
  (v) Administrator approval available                        Ready

Setup can continue. Items marked (~) are handled for you.
                                              [ Check again ]  [ Next ]
```

- **Detects:**
  - Windows edition, build and x64 architecture, against what WSL Containers and
    the release support.
  - Virtualization enabled in firmware; required Windows features; a restart
    already pending.
  - WSL Containers presence and version; .NET runtime.
  - Free space on the suggested drive; physical memory against the default
    session size.
  - Console port: listeners, HTTP.sys URL reservations and Windows excluded port
    ranges (Hyper-V and WSL often reserve ranges). If 443 is unavailable, the
    first free port from a short preferred list (9443 first) is proposed.
  - Native ports 7443, 7444 and 7446 free, or already owned by Native.
  - Reachability of the release's image registries, honouring the system proxy.
  - Whether the user can approve elevation.
  - An existing Native service, and a saved WSL deployment profile.
  - A WSL container session with the installation's name owned by another
    Windows user. Session names are machine-wide, so a second user installing
    RokoRAG on the same PC needs another installation name.
- **Decides:** nothing, unless a row needs action. Missing or outdated .NET and
  WSL Containers are not questions: setup updates them.
- **Knows it worked:** every row is *Ready* or *Setup will take care of this*,
  and the summary line says "Setup can continue".

#### Version requirements

The minimums come from the release manifest, not from the wizard, so each
release states what it was built and tested against. **Show details** lists the
found and required version of each row. The same checks run again on
[R1](#r1-welcome-back) and in [Repair](#m1-rokorag-is-already-installed), since
Windows Update or another program can change them between runs.

| Component | Minimum | Why | Older version found | Missing |
| --- | --- | --- | --- | --- |
| Windows | x64, and the build WSL Containers requires (to be confirmed, see open questions). The deployer is built for Windows 10.0.19041 APIs or later | WSL Containers and the deployer | *You need to do something*: "Install Windows updates, then select Check again." | Not applicable |
| WSL, which includes WSL containers and `wslc.exe` | 3.0.5, as reported by `wsl --version`. WSL containers need 2.9.3 or later; the `HostLoopback` session setting the deployer uses needs 3.0.5 or later | The application runs in a WSL container session | *Setup will take care of this*: update automatically | *Setup will take care of this*: install, and turn on the Windows features it needs |
| .NET runtime, both Microsoft.NETCore.App and Microsoft.AspNetCore.App | The .NET 10 patch recorded in the release manifest, installed machine-wide under Program Files | Native and the deployer are framework-dependent .NET 10 applications | *Setup will take care of this*: install that patch or newer automatically | Same |

Rules for each check:

- **Newer is accepted** within the same major version. A newer major version
  alone does not count: .NET 11 does not run a .NET 10 application, so setup
  still installs .NET 10 beside it.
- **Never downgrade, never remove.** Setup adds a .NET runtime side by side and
  leaves other versions in place. It never replaces a newer WSL Containers
  with an older one.
- **A private copy doesn't count.** Only the machine-wide .NET under Program
  Files is checked, because the Native service can't use a developer's SDK or
  a per-user install.
- **The minimum is a floor, not a pinned version.** Setup always installs the
  newest release Microsoft offers for the required major version, never the
  exact version in the manifest. The manifest's minimum only decides whether
  the installed version is too old.
- **Downloads are verified.** A downloaded .NET or WSL Containers installer must
  match the checksum Microsoft publishes for it, and carry a valid Authenticode
  signature whose signer is Microsoft Corporation. `setup.ps1` today checks the
  checksum and that the signature is valid, but not who signed it; the
  installer adds the signer check.
- **Patching after install is Microsoft's channel.** Because the runtimes are
  ordinary machine-wide Microsoft installations, later security fixes arrive
  through Microsoft's update mechanisms rather than waiting for a RokoRAG
  release (to be confirmed per component, see open questions). Repair and
  RokoRAG Control check the floor again, so a PC that falls behind is brought
  up to date the next time either runs.
- **Updates are automatic.** There is no separate question for .NET or WSL
  Containers. Selecting **Install** on [N7](#n7-ready-to-install), which lists
  each update, is the approval, and the one Windows administrator prompt covers
  them.
- **Other WSL work is named, not asked about.** Updating WSL Containers stops
  everything running in WSL on this PC. When setup finds running WSL
  distributions or programs that use WSL, such as Docker Desktop, the row says
  so, and N7 repeats it:

  ```text
    (~) WSL 2.9.1 found, 3.0.5 needed                  Setup will update it
        Updating stops what's running in WSL on this PC: Ubuntu-24.04 and
        Docker Desktop. Save your work there first. They start again the next
        time you use them.
  ```

  Setup stops WSL only at the moment of the update, not while the user is still
  choosing settings. Distributions, containers and their data are kept.
- **Only blockers that setup can't fix ask the user to act:** Windows too old
  for WSL Containers, virtualization off in firmware, or an organization policy
  that blocks installing .NET or WSL Containers. Each uses the blocking-row
  pattern below, with the reason and what to do.

What the user sees when both need updating:

1. **N2** shows both rows as *Setup will update it*. **Next** is enabled
   straight away.
2. **N7** lists "Updates: .NET 10 runtime to 10.0.4; WSL to 3.0.5
   (stops Ubuntu-24.04 and Docker Desktop)" and, when known in advance,
   "Restart: Once".
3. After **Install** and the single administrator prompt, the first stage of
   [N8](#n8-installing), **Update Windows components**, installs .NET, then
   WSL Containers, and checks both versions again.
4. If either update needs a restart, setup goes to
   [RB1](#rb1-restart-required) and continues after sign-in. Otherwise it
   carries straight on. A restart that Windows reports only after an update,
   and that N2 could not predict, uses the same screen.
5. If an update fails, the stage uses the [failure pattern](#failures-and-recovery):
   "The WSL Containers update didn't finish. Nothing in RokoRAG has changed
   yet." with **Retry**.

Row states and their copy pattern:

| State | Marker | Copy pattern | Blocks Next |
| --- | --- | --- | --- |
| Ready | `(v)` | What was found | No |
| Setup will take care of this | `(~)` | "Setup will ..." plus "restart needed" when true | No |
| You need to do something | `(!)` with an action link | What is wrong, why RokoRAG needs it, what to do | Yes |

A blocking row expands in place, for example:

```text
  (!) Virtualization is turned off                       Action needed
      RokoRAG runs its application in a lightweight virtual machine, which
      needs virtualization. Setup can't turn it on for you.
      To fix it: restart into your PC's firmware settings (UEFI/BIOS) and turn
      on "Intel Virtualization Technology", "SVM" or "AMD-V". On a work PC,
      your IT department may need to do this.
      [ Restart into firmware settings ]  [ How to do this ]
```

### N3. Where to keep RokoRAG

```text
Where should RokoRAG keep its data?

RokoRAG stores its application, your document index and its database in one
folder. The database is encrypted.

  Folder:  C:\Users\<you>\AppData\Local\RokoRAG\wsl            [ Change... ]

  Estimated space needed
    RokoRAG application                         <NN> GB
    Document index and database        grows with your documents
    Free on C: after setup                      <NN> GB      (v) Enough

Indexing many documents needs more space. You can't move this folder later
without reinstalling.
                                                              [Advanced...]
```

- **Detects:** the suggested folder (the WSL deployer's default storage path);
  each fixed local drive with its free space; the application size from the
  release's image catalog.
- **Decides:** keep the folder, or choose a folder on another **local fixed**
  drive. Network drives, removable drives, FAT32 and folders inside OneDrive are
  refused with the reason ("OneDrive can't hold RokoRAG's virtual disk. Choose a
  folder that isn't synced.").
- **Advanced:** session memory (default 8 GB), CPU limit, installation name.
- **Knows it worked:** the estimate shows *Enough*; otherwise the shortfall is
  shown in GB and **Next** stays disabled.

### N4. Who reads your files

The one decision that changes what RokoRAG can see. The wording follows
[the file-access account explanation](#the-file-access-account).

```text
Which Windows account should RokoRAG use to read files?

Native, RokoRAG's file service, opens documents as one Windows account. RokoRAG
can only index and return documents that this account is allowed to read:
Windows permissions decide, not RokoRAG.

Everyone you later connect, through the Console, Claude or ChatGPT, sees
documents through this account.

  (o) My Windows account  (<PC name>\<you>)
      Simplest when only you use RokoRAG. RokoRAG can read what you can read.

  ( ) A separate account
      Recommended for production and when other people use RokoRAG. You then
      give that account read access to the folders you want to search.
        (o) Create a local account named RokoRAG-Reader
        ( ) Use an existing account: [____________________]

  [ Enter password... ]   (v) Password checked. This account can run Native.

Windows keeps this password for the Native service. If you change it later,
open RokoRAG Control and choose Repair.
```

- **Detects:** the signed-in account; whether it is a Microsoft account or
  domain account; whether the account has a password (accounts that only use a
  PIN or Windows Hello may not know theirs); an existing Native service and its
  account, which preselects it.
- **Decides:** which account; enters the password in the Windows credential
  prompt (never a plain text box in the wizard). For a new local account, setup
  generates a strong password the user never sees and creates the account
  without administrator membership.
- **Knows it worked:** "Password checked. This account can run Native" after a
  test logon; the right to run as a service is granted during install.
- If the signed-in account is a Microsoft account, a note appears under the
  first option: "Use your Microsoft account password, not your PIN." with a link
  to **I don't know my password**, which recommends a separate account.

### N5. HTTPS certificate

All three certificate methods are on the main path, in the same order as server
setup and [HTTPS and certificates](../install/https.md). The method decides what
the next screen asks for, so the Console address is chosen there.

```text
How should the Console get its HTTPS certificate?

The Console is a secure website. Its certificate proves to browsers that they
have reached this RokoRAG installation. Choose where the certificate comes from.

  ( ) Get a certificate automatically (ACME, for example Let's Encrypt)
      For a public DNS name such as rokorag.example.com. Renews itself.
      Needs inbound port 80 from the internet, or a Cloudflare DNS API token.

  ( ) Use my organization's certificate
      A PFX file, or a PEM certificate chain and private key, issued for the
      Console's address. You replace it before it expires.

  ( ) Create a certificate on this PC (best for evaluation)
      Needs no DNS name or certificate files. Setup creates it and asks Windows
      to trust it on this PC. Other computers must be set up to trust it, and
      it doesn't renew itself.

                                                       [ Help me choose ]
```

- **Detects:** the saved method on a rerun, which is preselected; whether the PC
  is joined to a domain, which adds "Your organization may already issue
  certificates for this PC. Ask your IT department." under the second option.
- **Decides:** the method. Nothing is preselected on a first install, so a
  production installation never ends up with a created certificate by accepting
  defaults. **Next** stays disabled until a method is chosen.
- **Help me choose** shows
  [Which certificate should I choose?](#which-certificate-should-i-choose).
- **Knows it worked:** **Next** opens the matching detail screen: N5a, N5b or
  N5c.

### N5a. Get a certificate automatically

```text
Get a certificate automatically

  Console address (public DNS name)  [ rokorag.example.com          ]
        (v) Resolves to 203.0.113.24
        (v) From this PC, that address leads back to this PC
  Email for expiry notices           [ it@example.com               ]

  How should the certificate authority check that you control this name?

  (o) HTTP: the authority connects to this PC on port 80
        (v) Port 80 is free on this PC
        Setup allows port 80 in Windows Firewall. Your router or network
        firewall must forward port 80 from the internet to this PC. Port 80
        only answers these checks; it never serves the Console.

  ( ) Cloudflare DNS: setup adds a temporary DNS record
        Cloudflare API token  [ Enter token... ]
        (v) The token can edit DNS records for example.com
        Needs no inbound connection.

  Console address:  https://rokorag.example.com:9443           (v) Available

  Setup gets the certificate during installation. This can take up to five
  minutes. RokoRAG renews it automatically while RokoRAG is running.
                                                              [Advanced...]
```

- **Detects:** that the name is a fully qualified DNS name; what it resolves to,
  publicly and from this PC; whether a connection to it from this PC reaches this
  PC (RokoRAG's own services use the address too); whether port 80 is free, and
  which program holds it if not (often IIS or another HTTP.sys listener); for
  Cloudflare, the token's permissions for the zone (Zone Read and Zone DNS
  Edit).
- **Decides:** the name, the email address, the validation method, and the
  token, entered without echo and kept in protected installation storage for
  renewals.
- **Cannot detect:** whether the router forwards port 80 from the internet.
  The screen says so: "Setup can't check your router from here. If the
  certificate authority can't reach port 80, setup tells you during
  installation."
- **Advanced:** ACME server (default Let's Encrypt), and a test against the
  authority's staging service.
- **Knows it worked:** every check above shows `(v)` and the Console URL shows
  *Available*. The certificate itself is proven during installation, in the
  HTTPS stage of [N8](#n8-installing). If it fails there, setup stops and never
  falls back to HTTP.

### N5b. Use your organization's certificate

```text
Use your organization's certificate

  Certificate file  [ C:\certs\rokorag.pfx                  ] [ Browse... ]
                    A PFX file, or a PEM certificate chain with a key file
  Password          [ Enter password... ]   Only if the file has one. Not kept.

  Setup read this certificate:
    Issued to       rokorag.corp.example.com, rokorag
    Issued by       Example Corp Issuing CA 2
    Valid until     12 Jan 2028                   (v) 411 days left
    Use             (v) Server authentication
    Private key     (v) Matches the certificate
    Chain           (v) Complete, and trusted by Windows on this PC

  Console address
    (o) rokorag.corp.example.com     (v) Resolves to this PC
    ( ) rokorag                      (!) Doesn't resolve from this PC

  Console address:  https://rokorag.corp.example.com:9443      (v) Available

  Setup keeps a protected copy of the certificate and key. You can remove
  C:\certs\rokorag.pfx after setup.
```

- **Detects:** the format from the file's contents; for PEM, asks for the key
  file and whether it is encrypted; the names the certificate covers, offered as
  Console addresses and marked by whether they resolve to this PC; validity
  dates, server-authentication use, key match and chain completeness; whether
  Windows on this PC trusts the issuing authority.
- **Decides:** the file, its password if any (protected entry, used once and
  not kept), and which covered name is the Console address. A wildcard
  certificate (`*.corp.example.com`) shows a text box for the host name instead.
- **If the issuing authority isn't trusted on this PC:** "Windows on this PC
  doesn't trust Example Corp Root CA. Add your organization's CA certificate
  file, and setup asks Windows to trust it." with **Browse...**. Approval uses
  the same explanation and Windows prompt as
  [N8a](#n8a-trust-rokorags-certificate).
- **Refused, with the reason:** expired or not-yet-valid certificates, a key that
  doesn't match, a certificate not issued for server use, and a certificate that
  covers no name resolving to this PC. A certificate that expires within 30
  days shows a warning but can be used.
- **Knows it worked:** every row shows `(v)` and the Console URL shows
  *Available*.

### N5c. Create a certificate on this PC

```text
What address will you use to open the Console?

You'll open the Console in your browser at this address. RokoRAG's own services
use it too, so it must lead to this PC.

  (o) 192.168.13.151        Wi-Fi      This PC and others on your network
  ( ) LAPTOP-42.contoso.com  Network name  Resolves to 192.168.13.151
  ( ) Another address: [________________________]

  Console address:  https://192.168.13.151:9443                (v) Available

  Certificate valid for  [ 365 ] days

  Setup will create a certificate for this address, so your browser can open
  the Console without a warning. You'll approve it in a moment. Other
  computers that open the Console need to trust it too: setup shows how at
  the end.
                                                              [Advanced...]
```

- **Detects:** the PC's non-loopback IPv4 addresses with their adapter names; the
  computer's DNS name and what it resolves to; whether each address was assigned
  by DHCP; the port chosen in [N2](#n2-check-this-pc).
- **Decides:** which address, or types one.
- **Validation, inline as the user types**, before anything is deployed:
  - Must be a hostname or IPv4 address that resolves to an address on this PC.
    "rokorag.example.com points to 10.0.0.8, which isn't this PC."
  - `localhost` and `127.0.0.1` are refused: "RokoRAG's own services reach the
    Console at this address, and for them 'localhost' means something else.
    Choose this PC's network address."
  - Adapters for VPNs, WSL or Hyper-V virtual switches are listed last with
    "May not work when the VPN is off".
  - A DHCP address shows: "Your network assigned this address. If it changes,
    the Console stops opening until you run Repair." The network name is
    preselected instead when it resolves to this PC.
  - The port is rechecked; if taken in the meantime, the next free one is
    proposed.
- **Decides, continued:** the certificate lifetime, 365 days by default (1 to
  36,500). Created certificates don't renew themselves; RokoRAG Control reminds
  the user 30 days before expiry.
- **Advanced:** trust for all users of this PC instead of this user only.
- **Knows it worked:** the full Console URL is shown with *Available*.

On every N5 detail screen, **Advanced** also holds the HTTPS port proposed in
[N2](#n2-check-this-pc).

### N6. First administrator

```text
Create the first Console administrator

You'll sign in to the Console with this account. You choose a temporary password
now and a permanent one when you first sign in. Signing in also needs an
authenticator app on your phone, such as Microsoft Authenticator.

  Username              [ admin              ]
  Email                 [                    ]
  Temporary password    [ ************** ] (eye)   At least 14 characters (v)
  Confirm password      [ ************** ] (eye)   Matches (v)

Setup doesn't store this password. If setup is interrupted before your account
is created, it asks for it again.
```

- **Detects:** existing administrator accounts on rerun. If any exist, the screen
  is replaced with "Your existing administrator accounts are kept" and no fields.
- **Decides:** username, email and temporary password. Password boxes are
  protected entry (no clipboard copy out, no autocomplete, reveal on press).
- **Knows it worked:** each field shows its check; the password is held in memory
  only until the account is created.

### N7. Ready to install

```text
Ready to install

  Storage         C:\Users\<you>\AppData\Local\RokoRAG\wsl    (<NN> GB)
  Reads files as  <PC name>\<you>
  Console         https://192.168.13.151:9443
  Certificate     Created on this PC, valid for 365 days
                  (or: Let's Encrypt, HTTP check on port 80, renews itself)
                  (or: Example Corp Issuing CA 2, valid until 12 Jan 2028)
  Administrator   admin (temporary password set)
  Firewall        Setup will allow RokoRAG's local connections
  Updates         .NET 10 runtime to 10.0.4
                  WSL to 3.0.5 (stops Ubuntu-24.04 and Docker Desktop)
  Restart         Not needed

What happens next
  1. Windows asks you to approve administrator changes.
  2. For a certificate created on this PC, or a CA certificate you added,
     Windows asks you to trust it. Setup explains this first.
  3. Setup downloads and starts RokoRAG. This can take a while, depending on
     your connection. You can use your PC or step away.

                                           [ Back ]  [ Install ]  [ Cancel ]
```

- **Detects:** nothing new; restates every choice, with **Change** links back to
  each screen.
- **Decides:** **Install**.
- **Knows it worked:** the Windows administrator approval prompt appears next.

### N8. Installing

```text
Installing RokoRAG

  (v) Install Native, the file service                          Done
  (v) Turn on secure HTTPS for 192.168.13.151                   Trusted
  (>) Get the RokoRAG application
      [##################..........]  3.1 of 5.4 GB  12 MB/s  about 4 min left
      Part 7 of 14
  ( ) Prepare the encrypted database
  ( ) Connect RokoRAG to Native
  ( ) Start RokoRAG
  ( ) Create your administrator account
  ( ) Check the Console address

You can use your PC or step away. If setup is interrupted, run it again:
finished steps aren't repeated.
                                                  Show details  [ Cancel ]
```

Stages, in order, with the verification that marks each one done:

| Stage on screen | Work | Done when |
| --- | --- | --- |
| Update Windows components (only when needed) | Install or update the .NET 10 runtime, then WSL Containers and the Windows features it needs; may lead to [RB1](#rb1-restart-required) | Both versions meet the release manifest's minimums when checked again |
| Install Native, the file service | Native MSI, account rights, firewall rules | Native service answers its readiness check |
| Turn on secure HTTPS | Created: generate the local CA and server certificate into protected storage, then the trust prompt ([N8a](#n8a-trust-rokorags-certificate)). Organization's: import the certificate and key into protected storage, plus the trust prompt if a CA file was added. ACME: request the certificate and complete the HTTP or DNS check | Certificate chain validates for the chosen address with the Windows store |
| Prepare WSL Containers | Create or reopen the named session in the chosen storage folder | Session starts and reports its version |
| Get the RokoRAG application | Import bundled images, fetch pinned images | Every image digest matches the release catalog |
| Prepare the encrypted database | Initialize and migrate | One-time migration finished successfully |
| Connect RokoRAG to Native | Same-PC pairing; reuse a matching pairing; [conflict](#n8b-native-is-connected-to-another-installation) | Connection verified through the application gateway |
| Start RokoRAG | Start services | Every service reports ready ("9 of 12 ready" while waiting) |
| Create your administrator account | First administrator, or keep existing | Account exists in the identity service |
| Check the Console address | Open the Console URL with system certificate validation | Sign-in page returned over HTTPS without a certificate error |

Progress copy rules:

- Downloads show bytes, rate and time remaining, per release rather than per
  image. **Show details** names the current image.
- A stage that has run longer than expected without progress says so without
  alarm: "Still starting. The first start can take several minutes." A stage
  is only declared failed by a real error or its documented timeout.
- The taskbar button shows progress, and a Windows notification appears when
  setup finishes or needs the user.

### N8a. Trust RokoRAG's certificate

Shown for a certificate created on this PC, and, with the organization's CA
name in place of RokoRAG Local CA, when the user added a CA certificate in
[N5b](#n5b-use-your-organizations-certificate). It is never shown for ACME or
for an organization's certificate that Windows already trusts. It appears as an
in-wizard explanation immediately before the Windows dialog, so the user
recognises it. The wording follows
[the certificate trust explanation](#certificate-trust).

```text
Windows will ask you to trust RokoRAG's certificate

Browsers only open secure websites whose certificate comes from an authority
they trust. Public websites get theirs from companies such as DigiCert.
RokoRAG runs only on this PC, so setup has created its own small authority,
"RokoRAG Local CA (<installation>)", for this installation.

When you select Continue, Windows shows a Security Warning. Check that the
thumbprint matches this one, then select Yes:

    Thumbprint: 3A7F 91C2 ... 0B44

  - It's used only by this installation, and only for
    https://192.168.13.151:9443.
  - Its private key stays in protected storage on this PC.
  - Uninstalling RokoRAG removes this trust.

                                                            [ Continue ]
```

- **If the user selects No in the Windows dialog:**

  ```text
  The certificate isn't trusted yet

  Setup can continue, but your browser will show a warning on the Console
  and Open Console stays unavailable until you trust it.

      [ Try again ]   [ Continue without trusting ]
  ```

- **If policy blocks adding a certificate authority** (common on managed PCs):
  "Your organization doesn't allow adding certificate authorities on this PC.
  Ask your IT department to trust the file below, or go back and choose **Use
  my organization's certificate**." with **Show file** for the public CA file
  and **Change certificate method**, which returns to
  [N5](#n5-https-certificate) with the other choices kept.

### N8b. Native is connected to another installation

Shown only when Native already has a pairing that does not belong to this
installation. A pairing that matches this installation is reused silently and
reported in the stage row as "Already connected". Setup waits on this screen with
no timeout.

```text
Native on this PC is connected to another RokoRAG installation

Native can be connected to one RokoRAG installation at a time. It's currently
connected to:

    Installation   rokorag-dev   (ID 1a2b3c...)

If you connect this installation instead:
  - rokorag-dev loses access to this PC's files as soon as this one connects.
    Its searches and chat clients stop returning documents.
  - Nothing is deleted. rokorag-dev keeps its index and settings, and can be
    connected again later.

  [ ] I understand that rokorag-dev will lose access to this PC's files.

      [ Replace connection ]          [ Keep rokorag-dev and stop setup ]
```

- **Replace connection** stays disabled until the checkbox is ticked.
- **Keep ... and stop setup** saves progress; rerunning setup returns here.
- The pairing code is created by the elevated engine and handed directly to the
  deployer in memory. It is never shown, copied or written to disk.

### N9. RokoRAG is ready

```text
RokoRAG is ready

  (v) RokoRAG application         Running
  (v) Sign-in service             Running
  (v) Native                      Connected, reading files as <PC name>\<you>
  (v) Secure address              https://192.168.13.151:9443   Trusted

                       [ Open Console ]

Next, in the Console:
  1. Sign in as admin with your temporary password, then choose a new one.
  2. Scan the QR code with your authenticator app.
  3. Add a folder to search, under Watched folders.

  Opening the Console from other computers?
  Show how to trust this certificate    (only for a certificate created here)

  [x] Start RokoRAG when I sign in to Windows
  [x] Show RokoRAG Control in the notification area

RokoRAG keeps running after you close setup. RokoRAG Console and RokoRAG
Control are in the Start menu.                                    [ Close ]
```

- **Detects:** final health of each check, which decides the state of **Open
  Console**.
- **Decides:** startup and notification area options.
- **Knows it worked:** all four checks pass and **Open Console** is enabled. If
  any check failed, its row shows the reason and an action (for example **Trust
  certificate**), and **Open Console** stays disabled with the line "Open
  Console becomes available when every check passes."

## Install that requires a reboot

A restart is needed when Windows features for WSL Containers must be turned on,
or when Windows already has a restart pending. The installer finds this in
[N2](#n2-check-this-pc), so the user is never surprised in the middle of the
install.

### N2 with a restart needed

```text
  (~) WSL Containers          Setup will install it. Restart needed.
  ...
Setup can continue. Your PC will need to restart once, after setup turns on
WSL Containers. You'll make all your choices first.
```

The user goes through N3 to N7 as normal; **Ready to install** shows
"Restart: Once, after WSL Containers is turned on". Setup runs the per-machine
packages, then stops at RB1.

### RB1. Restart required

```text
Restart your PC to continue

  (v) Update Windows components                  Done, restart needed
  (v) Install Native, the file service                          Done
  ( ) Remaining steps continue after you restart and sign in

Save your work in other apps first. After you sign in again as <you>, setup
opens by itself and continues. Your choices are saved; you'll only need to
enter the administrator password again.

                                   [ Restart later ]   [ Restart now ]
```

- **Detects:** the restart requirement reported by the package.
- **Decides:** now or later. **Restart later** closes setup and leaves a
  Windows notification: "Restart to finish setting up RokoRAG."
- **Knows it worked:** setup reopens after sign-in (registered to run once for
  this Windows user only).

### R1. Welcome back

Shown after the restart, and whenever setup is run with saved progress.

```text
Welcome back. Let's finish setting up RokoRAG.

  (v) Check this PC
  (v) Your settings
  (v) Update Windows components
  (v) Install Native, the file service
  ( ) Turn on secure HTTPS for 192.168.13.151
  ( ) Get the RokoRAG application
  ...

Setup checked the finished steps again; they're still in place.

  Temporary administrator password  [ ************** ]
  Confirm                           [ ************** ]

                                          [ Change settings ]  [ Continue ]
```

- **Detects:** the checkpoint record, then re-verifies every finished stage (a
  checkpoint is a claim, not proof). A stage that no longer verifies is shown as
  "Will be done again" with the reason under **Show details**.
- **Decides:** re-enter secrets that were never stored (the administrator
  password, and the account password if Native was not yet registered); continue
  or change settings. Settings that would invalidate finished work (storage
  folder, address after the certificate was created) show what will be redone.
- **Knows it worked:** **Continue** goes straight to N8 at the first unfinished
  stage.

If the user signs in as a different Windows user, setup does not resume for them.
Running it as that user explains: "Setup was started by <other user>. Sign in
as <other user> to finish, or start a separate installation."

## Repair an existing installation

Running the installer when RokoRAG is installed opens maintenance mode. RokoRAG
Control's **Repair** opens the same screen.

### M1. RokoRAG is already installed

```text
RokoRAG is already installed on this PC

  Version <x.y.z>   Installation rokorag   https://192.168.13.151:9443

  (v) Native, the file service      Running, reading files as <PC name>\<you>
  (!) RokoRAG application           Stopped
  (v) Connection to Native          Connected
  (v) Secure address                Trusted, certificate valid until 27 Nov 2027
                                    (or: Let's Encrypt, renews automatically)
  (v) Administrator accounts        1 found

What would you like to do?

  (o) Repair  (recommended)
      Checks every part of RokoRAG and fixes what isn't working. Your document
      index, settings, connection to Native, administrator accounts and
      certificate are kept.
  ( ) Update the file-access account password
  ( ) Remove RokoRAG

                                                     [ Next ]  [ Close ]
```

- **Detects:** installed version; each component's health, using the same
  verifications as N8; the saved deployment profile.
- **Decides:** the action. When everything is healthy the heading reads
  "RokoRAG is installed and working" with **Open Console** as the primary button,
  and Repair stays available.
- **Knows it worked:** the status list. A component that is only stopped also
  offers **Start RokoRAG** inline, since starting is not a repair.
- A qualified newer release adds **Update RokoRAG** and shows both versions.
  Before the update, explain downtime and the local recovery copy. An
  unsupported source release keeps its existing controls and shows which
  installer can update it.
- During first-run setup with an existing managed Native service, ask before
  replacing its binaries and restarting it. Explain that its Windows service
  account, identity, and keys are kept. Show any later pairing decision on its
  own prompt.

During an update, show progress for preflight, the recovery copy, Native, the
database migration, application checks, and reopening the Console. On failure,
stop the activity indicator and retain the error when diagnostics are saved.
When interrupted, **Resume update** either completes the committed release or
recovers the previous release. Show a recovery error and retain the copies if
recovery requires attention.

### M2. Repairing

The N8 progress screen, headed "Repairing RokoRAG". Each stage first verifies,
and shows "Already working" without doing anything when it passes. The header
repeats the promise:

```text
Repair keeps your document index, settings, connection to Native,
administrator accounts and certificate.
```

- A pairing that still verifies is reused. A pairing rejected by Native is never
  replaced automatically: setup stops at a screen explaining that Native no
  longer recognises this installation, and offers **Connect again**, which goes
  through the same consent rules as [N8b](#n8b-native-is-connected-to-another-installation)
  when another installation is connected.
- The certificate is repaired according to its method, and only if it is
  missing, expired or no longer covers the saved address:
  - Created on this PC: issued again by the same local CA, so trust is kept.
  - ACME: requested again with the saved account and validation method.
  - Organization's certificate: setup can't renew it. It stops and asks for a
    replacement file, using the N5b checks: "Your certificate expired on
    12 Jan 2028. Choose the renewed certificate file from your IT department."
- The administrator step reports "Existing accounts kept".

### M3. Repaired

The [N9](#n9-rokorag-is-ready) screen, headed "RokoRAG is repaired", plus a
line per component that was fixed: "Started the RokoRAG application",
"Renewed the Native service password".

### M4. Remove RokoRAG

Not required by the brief; proposed so that uninstall follows the same rules.

```text
Remove RokoRAG from this PC

Setup will remove RokoRAG's programs, the Native service, its firewall rules,
the Start menu entries and the trust in RokoRAG's certificate.

Kept, so you can reinstall later:
  - Your document index and database
  - Your settings and the connection identity
  - Native's keys, which are needed to open the encrypted database

  [ ] Also delete my RokoRAG data. This can't be undone.

                                                  [ Remove ]  [ Cancel ]
```

Ticking the data option asks for a second confirmation naming the folder and its
size. Native's keys are never deleted from this screen, matching
`uninstall.ps1` today.

## Failures and recovery

Every failure uses one pattern, in the stage where it happened:

```text
  (!) <Stage name>                                              Stopped

      <What happened, in one sentence, without jargon.>
      <What is safe: what was kept.>
      What you can do: <one or two concrete actions>.

      [ Retry ]   [ Show details ]   [ Save diagnostics ]   [ Stop setup ]
```

- The primary action is the one most likely to work, usually **Retry**.
- **Show details** gives the stage ID, the failed check, the exit code or error,
  the last log lines and the log folder.
- **Save diagnostics** writes a ZIP to the Desktop and says so. Passwords,
  pairing codes, private keys and tokens are removed.
- **Stop setup** keeps verified work, as for Cancel.

Sample copy for the failures in the acceptance checks:

| Situation | What happened | What you can do |
| --- | --- | --- |
| Prerequisite unavailable: virtualization off | "Virtualization is turned off in this PC's firmware." | "Turn it on in your PC's firmware settings, then select Check again." **Restart into firmware settings** |
| Prerequisite unavailable: WSL blocked by policy | "Your organization's settings don't allow WSL on this PC." | "Ask your IT department to allow WSL Containers, then run setup again." |
| Not enough disk space | "C: needs <NN> GB more free space." | "Free up space or choose a folder on another drive." **Choose another folder** |
| Port taken after the check | "Another program started using port 9443." | "Setup can use port 9444 instead." **Use 9444** |
| Address no longer on this PC | "192.168.13.151 isn't this PC's address any more. Your network may have changed it." | "Choose the current address. Setup will update the certificate." |
| Download failed | "RokoRAG couldn't finish downloading. The connection was interrupted three times." Kept: "The parts already downloaded." | "Check your internet connection or proxy, then select Retry." |
| Service startup failed | "RokoRAG's database didn't finish its first-time setup." Kept: "Your settings and downloaded files." | "Select Retry. If it stops again, select Save diagnostics and send the file to your RokoRAG contact." |
| Native not ready | "Native, the file service, didn't start within 60 seconds." | "Select Retry. If the password for <account> changed, select Update password." |
| Certificate check failed at the end | "Windows doesn't trust the Console's certificate yet." | **Trust certificate** (returns to N8a) |
| ACME: HTTP check failed | "Let's Encrypt couldn't reach this PC on port 80 at rokorag.example.com." Kept: "Everything else; HTTPS stays off until a certificate is issued." | "Check that your router forwards port 80 to this PC, then select Retry, or switch to Cloudflare DNS." **Change validation method** |
| ACME: DNS check failed | "Cloudflare didn't accept the DNS change for example.com." | "Check that the token can edit DNS for this zone, then enter it again." |
| ACME: rate limit | "Let's Encrypt has issued too many certificates for this name recently." | "Wait and select Retry later. Setup keeps your progress." |
| Organization's certificate rejected | "This certificate doesn't cover rokorag.corp.example.com", "The password is wrong", or "The chain is missing Example Corp Issuing CA 2" | "Ask your IT department for a PFX that includes the private key and full chain." |
| Interrupted (power loss, closed window) | Next run opens [R1](#r1-welcome-back) | **Continue** |

Retry and repair never delete the database, the index, the pairing, credentials,
certificates or downloaded images to make a stage pass. When a stage cannot
proceed without that, it stops and explains instead.

## Plain-language explanations

These blocks are reused in the wizard, in **Learn more** links and in the
installation guide, so the explanation is the same wherever the user meets it.

### The file-access account

> **Which account reads my files, and why does it matter?**
>
> RokoRAG never reads files by itself. A Windows service called Native does it,
> and it signs in to Windows as one account to open each file. Windows then
> applies that account's permissions, exactly as it would if that person opened
> the file in Explorer.
>
> So RokoRAG can only index and show documents this account can read. If it
> can't open a folder, RokoRAG can't see it, and nothing in RokoRAG can change
> that.
>
> In this evaluation, everyone you connect, including Claude or ChatGPT
> connections, sees documents through this one account. Choose an account that
> can read what you want to search, and nothing you wouldn't want shared.
>
> Windows needs the account's password to run Native in the background. It is
> stored by Windows for the service, not by RokoRAG. If the password changes,
> run **Repair** so Native can still start.

### Which certificate should I choose?

> **Which HTTPS certificate should I choose?**
>
> | If... | Choose | You'll need |
> | --- | --- | --- |
> | Your organization issues certificates for its servers | **Use my organization's certificate** | A PFX file, or PEM certificate and key, for the Console's address, from your IT department |
> | This PC has a public DNS name, and it can be reached from the internet on port 80 or its domain is managed in Cloudflare | **Get a certificate automatically** | The DNS name, an email address, and port 80 forwarding or a Cloudflare API token |
> | You're trying RokoRAG on this PC | **Create a certificate on this PC** | Nothing. Other computers that open the Console must be set up to trust it |
>
> For production, use your organization's certificate or an automatic one. A
> certificate created on this PC doesn't renew itself, and every other computer
> that opens the Console has to trust it by hand.

### Certificate trust

This explanation applies to a certificate created on this PC.

> **Why does Windows ask me to trust a certificate?**
>
> The Console is a secure (HTTPS) website. Browsers only open secure websites
> without a warning when the site's certificate comes from an authority they
> trust, the way public websites use companies such as DigiCert.
>
> RokoRAG runs only on this PC, so there's no public authority to vouch for it.
> Setup creates a small authority for this installation, "RokoRAG Local CA",
> and uses it to issue a certificate for the address you chose. Trusting it tells
> Windows that this certificate is genuine, so Edge and Chrome open the Console
> without a warning.
>
> - It belongs to this installation only, and its private key stays in protected
>   storage on this PC.
> - Windows shows a Security Warning when you approve it. Check that the
>   thumbprint matches the one setup shows.
> - Never click through a certificate warning on the Console instead. If you see
>   one, run **Repair**.
> - Uninstalling RokoRAG removes the trust.
> - Firefox keeps its own list of trusted authorities. Use Edge or Chrome for the
>   evaluation.

## Advanced settings

**Advanced...** opens a panel on the screen it belongs to; it is never a separate
path through the wizard. Changed advanced values are listed on **Ready to
install** with "(advanced)".

| Screen | Setting | Default | Why it is advanced |
| --- | --- | --- | --- |
| N3 Storage | Session memory | 8 GB | Only matters for large document sets or small PCs |
| N3 Storage | CPU limit | All processors | Same |
| N3 Storage | Installation name | `rokorag` | Names the session and state folder; only for several installations |
| N4 File access | Leave firewall rules to my organization | Off | Only where IT manages the firewall; then IT must allow RokoRAG's local connections |
| N5a, N5b, N5c | HTTPS port | 443, or the first free alternative | Chosen automatically |
| N5a ACME | ACME server, staging test | Let's Encrypt, no test | Only for a private ACME service or troubleshooting |
| N5c Created | Trust for all users of this PC | Off (this user only) | Broader trust than one user needs |
| N7 Ready | Image source (mirror registry) | Release default | Only for offline or mirrored networks |
| N7 Ready | Keep setup logs in another folder | Setup's log folder | Support use |

The certificate method and its details are deliberately not in this table: they
are on the main path in [N5](#n5-https-certificate).

Not offered in this milestone: chat identity modes other than Personal mode, GPU and audio transcription, observability, and backups. Defaults match the
current WSL deployer profile; chat clients and backups are configured later in
the Console.

## After setup: RokoRAG Control

The brief requires a Windows entry point to reopen, start and stop RokoRAG. The
installer adds **RokoRAG Control**, a small per-user app in the notification
area.

Closing setup or RokoRAG Control never stops RokoRAG. How the application stays
running is described in
[Keeping RokoRAG running](#keeping-rokorag-running).

```text
  RokoRAG  (v) Running
  -----------------------------
  Open Console
  Stop RokoRAG
  -----------------------------
  Status...
  Repair...
  Save diagnostics...
  [x] Start RokoRAG when I sign in
  -----------------------------
  Exit RokoRAG Control
```

- The icon shows Running, Starting, Stopped or Needs attention. **Status...**
  shows the same component list as M1.
- **Start RokoRAG** replaces **Stop RokoRAG** when stopped, and shows progress
  in a notification: "Starting RokoRAG... Ready. Open Console".
- **Exit** closes only the app, with no question. RokoRAG keeps running, and
  the next sign-in shows the icon again if the option is on.
- **Stop RokoRAG** asks first: "Stop RokoRAG? Searches and chat clients stop
  working until you start it again. Your documents and settings are kept."
- RokoRAG Control is optional. Turning off **Show RokoRAG Control in the
  notification area** changes nothing about whether RokoRAG runs.
- Start menu: **RokoRAG Console** opens the verified address, offering to start
  RokoRAG first when it is stopped; **RokoRAG Control** opens the app;
  **Repair RokoRAG** opens M1.
- Native remains a Windows service and starts with Windows. The application
  session is per-user, so it starts at sign-in. Unattended application startup
  before sign-in is a later milestone.

### Keeping RokoRAG running

What WSL containers provide, from Microsoft's documentation:

- `wslservice.exe` creates the session's utility VM and hands it to
  `wslcsession.exe`, a child process that runs as the user who created the
  session. Unlike a classic WSL 2 distribution, the VM does not depend on a
  terminal or open Windows file handles.
- A session shuts down after it has been idle for its idle timeout: 30 seconds
  by default for `wslc.exe`, set as `session.idleTimeout` in
  `%LOCALAPPDATA%\wslc\settings.yaml` and always greater than 0. That file only
  configures `wslc.exe`'s own sessions. Apps using the WSL container API, like
  the deployer, set their sessions up in code with `SessionSettings`; its
  `Timeout` property is documented only as "must be positive".
- API callers keep session and container handles while they run, and release
  them when finished or on idle timeout.
- Session names are machine-wide, and their name, creator and process ID are
  visible to every user of the PC.

The deployer already starts each service as a detached container: it creates it
with `wslc create --restart always`, starts it, and discards its output. The
foreground process that remains today does three other jobs: it holds the
session handle, holds the installation lock, and, when Claude is enabled, runs
the Claude Personal sign-in setup every 30 seconds.

**Recommendation: detached containers, with nothing holding the session open
unless a test shows it is needed.**

| Need | Handled by |
| --- | --- |
| Keep services running and restart one that crashes | Detached containers with `--restart always`, as today |
| Keep the session running | Running containers, if the test below confirms they count as activity. Otherwise a small per-user background process that only holds the session handle |
| Start RokoRAG at sign-in | A per-user task at sign-in that runs a start command and exits. It starts the saved installation's containers without redeploying or asking setup questions |
| Start, stop, status | RokoRAG Control, the Start menu and Repair, all using the same start and stop commands |
| Claude Personal sign-in setup | Moved into the application, so it runs whenever RokoRAG runs and depends on nothing on the Windows side |

Why this order:

- **Detached containers are the simplest.** RokoRAG then has no Windows process
  that can be killed, crash or be closed by mistake. Nothing appears in Task
  Manager beyond what WSL itself runs.
- **A holder process is the fallback, not the default.** If the session shuts
  down when no handle is held, even with containers running, a background
  process started at sign-in holds the handle. It also watches the session's
  termination event and starts it again, which a plain sign-in task cannot. It
  has no window. RokoRAG Control stays a separate, optional app, so closing it
  still stops nothing.
- **A service under a dedicated account is the production path to test next.**
  `wslcsession.exe` runs as whoever creates the session. A Windows service
  running as a dedicated account, as Native already does, might create the
  session at boot with nobody signed in. That would give the brief's later
  milestone, unattended startup before sign-in, without a different design. It
  is untested: it depends on WSL accepting a session from a service account
  with a loaded profile.

The test that decides between the first two, to run before building either:

1. Start RokoRAG with the deployer, then let the deployer exit and release every
   session and container handle.
2. Wait well past the idle timeout, for example five minutes, with no Console
   or chat traffic.
3. Check `wslc system session list` and the containers' state, and open the
   Console.
4. Repeat after locking the PC, after sleep and resume, and after signing out
   and back in. After a restart, check whether `--restart always` containers
   start again on their own when the session starts, or whether the start
   command must start them.

If RokoRAG is still serving at step 3, detached containers alone are enough.

## Where a customer may still need help

| Situation | What the installer does | What the customer may still need |
| --- | --- | --- |
| Virtualization off in firmware | Detects it, explains it, offers **Restart into firmware settings** | Finding the setting in their PC's firmware; IT on managed PCs |
| Managed PC blocks WSL, services or certificate authorities | Detects the policy where possible and names it | IT approval |
| Microsoft account signed in with a PIN only | Warns, recommends a separate account | Knowing or resetting their Microsoft account password |
| Separate file-access account | Creates it | Granting it read access to folders in Explorer; a guide link is shown on N9 |
| DHCP address changes, VPN or new network | Warns at N5; Repair detects the change | Choosing a stable name or a reserved address |
| Firefox | Explains that it keeps its own list | Importing the CA in Firefox, or using Edge |
| Created certificate, other computers | Shows how on N9, with the public CA file | Trusting the CA on each computer, or switching to an organization's certificate |
| ACME behind a router | Checks DNS and port 80 on this PC; reports a failed check during install | Forwarding port 80, or a Cloudflare token; split DNS if the router can't loop back |
| Organization's certificate | Reads it and names what is wrong | Getting a PFX with the private key and full chain from IT |
| Corporate proxy needing sign-in, or TLS inspection | Uses the system proxy; reports the failing host | Proxy credentials or an allow rule; possibly a mirror under Advanced |
| Antivirus blocking the virtual disk or service | Reports which stage failed and the blocked path | An antivirus exclusion |
| Pairing conflict | Names the other installation and the consequence; waits | Deciding which installation should own Native |
| First Console sign-in | Explains the authenticator app on N1, N6 and N9 | Installing the authenticator app |
| Adding the first watched folder | Links to the guide from N9 | Following the Console's watched-folder steps |

## Acceptance check mapping

| Acceptance check | Where the design covers it |
| --- | --- |
| Clean install without a terminal, Console without a certificate warning | N1 to N9, N8a; **Open Console** gated on the final URL check |
| Authorized document indexed and retrieved; outside document stays inaccessible | N4 explains the account; N9 next steps; Native permission checks unchanged |
| HTTPS with a hostname and with an IP address | N5c offers both and validates each |
| Certificate from an organization or ACME (proposed addition) | N5a and N5b checks before deployment; HTTPS stage verifies the result |
| Unusable address or occupied port caught before deployment | N2 port checks, N5a to N5c inline validation, port recheck before Install |
| Actual URL checked | Last stage of N8 opens the chosen URL with Windows certificate validation |
| Unavailable prerequisite | N2 blocking rows; failure table |
| Required reboot | N2 restart notice, RB1, R1 |
| Failed download, service startup failure | Failure pattern with Retry; resume from verified work |
| Rerun on a healthy installation | M1 "installed and working" |
| Repair a stopped component | M1 inline **Start**, M2 |
| Saved settings and protected state preserved | Repair promises on M1 and M2; retry rules |
| Conflicting Native pairing waits for the user | N8b, with no timeout |

## Open questions for engineering

1. **Session lifetime.** Run the test in
   [Keeping RokoRAG running](#keeping-rokorag-running): do running detached
   containers keep an API-created session alive after every handle is
   released, and across lock, sleep and sign-out? Also confirm:
   - what `SessionSettings.Timeout` controls. Microsoft's reference only says it
     must be positive; if it is the idle timeout, which value setup should use;
   - whether `--restart always` containers start again by themselves when a
     session starts after a restart;
   - that `apply` can return once services are ready, without stopping the
     session or keeping the installation lock, and that a separate start
     command can bring a stopped installation back without redeploying;
   - that the Claude Personal sign-in setup can move into the application.
     Today the deployer's foreground loop retries it every 30 seconds until
     Native acknowledges the Cloudflare address;
   - whether a Windows service running as a dedicated account can create and
     own the session, for unattended startup before sign-in.
2. **Certificate methods in the WSL deployer.** The current WSL profile uses a
   generated certificate. Do its ingress and HTTPS management support an
   organization's certificate and ACME as server setup does, and can port 80 be
   forwarded into the session for the HTTP check? Must ACME issuance wait until
   the services are running, which moves the HTTPS stage later in N8?
3. **Created certificate names.** Can the created certificate cover both the
   network name and the IP address, so the user does not have to choose? Can the
   containers use the address the user chose in every case N5c offers, and a
   public ACME name behind a router without loopback?
4. **Production on a per-user session.** The brief leaves unattended startup
   before sign-in to a later milestone. Because `wslcsession.exe` is per-user,
   RokoRAG runs only after the user has signed in, and ACME renewals happen only
   then. Until that milestone, should
   choosing ACME or an organization's certificate show a note that the
   installation is not yet suitable for unattended production use?
5. **Constraining the local CA.** Can the generated CA be name-constrained to the
   chosen address, so trusting it cannot vouch for other sites? That would make
   the trust explanation stronger.
6. **Trust scope.** Current-user Root store (Windows shows the Security Warning
   that N8a prepares for) or machine store from the elevated engine (no prompt,
   broader trust)? The design assumes current user by default.
7. **Disk estimate.** Can the release image catalog carry compressed and
   unpacked sizes, so N1 and N3 show real numbers?
8. **Same-PC pairing.** Confirm that the elevated engine can create the pairing
   code and pass it to the per-user deployer without a file or clipboard, and
   that a rejected pairing can be told apart from an unreachable Native.
9. **Conflict details.** What can Native report about the current controller
   (installation name, ID, when it last connected) for N8b?
10. **Existing developer installations.** Should setup adopt a deployment
    created from a checkout with `deployment.json`, or refuse with an
    explanation?
11. **WSL source.** WSL containers ship inside WSL itself, and Microsoft's
    documentation updates them with `wsl --update`. The design uses that, not a
    bundled copy. Confirm how setup verifies what `wsl --update` installs, how
    it behaves where the Microsoft Store is blocked by policy, and whether a
    signed WSL package from Microsoft's GitHub releases is the fallback. An
    offline install is out of scope: it would need a bundled, ageing copy, or
    an IT-staged one.
12. **Minimum versions.** Today the WSL Containers deployer checks only that
    WSL components are present, not their version, and Windows setup accepts
    any .NET 10 runtime, including 10.0.0. Confirm:
    - the minimum Windows build for WSL 3.0.5;
    - that the WSL version the release requires is recorded in the manifest
      next to the `Microsoft.WSL.Containers` package version, since a newer
      package may need a newer WSL;
    - the minimum .NET 10 patch level to record in the release manifest, with
      setup installing the newest .NET 10 release when the PC is below it;
    - which WSL Containers updates need a restart, so N2 can predict it;
    - how each runtime is patched after install: whether Microsoft Update
      services the machine-wide .NET 10 runtime on Windows client editions
      (and which Windows Update setting that needs), and whether WSL Containers
      updates itself.
    Publishing Native and the deployer self-contained was considered and is not
    recommended: it removes the .NET step but ships a frozen copy of .NET with
    every release.
13. **Signing and reputation.** Which certificate signs the bundle and MSIs, so
    SmartScreen does not warn on first download?
