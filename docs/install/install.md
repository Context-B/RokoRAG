<!-- doc: id=install.install; audience=people installing RokoRAG; applies_to=RokoRAG pre-release; reviewed=2026-11-25 -->

# Install RokoRAG

This guide covers the supported two-machine deployment.

- **Native**, a Windows service, on the **Windows Native host**. It reads your
  files and checks Windows permissions.
- **The Docker application** on a separate **Linux host**. A Linux virtual
  machine, for example under Hyper-V, is fine.

You install Windows first and create a pairing code there, then run server setup
on Linux and paste the code. For development on one Windows workstation, see the
[WSL Containers developer setup](../../server/deployment/windows/README.md).

Each numbered step is one action. The steps are grouped into stages, and each
stage ends with a **Checkpoint**: what you see when the whole stage has worked.
If you do not reach it, the "If" lines under the steps show where it went wrong.
If any setup run fails, fix the reported problem and run the same setup command
again: completed work, the pairing and your earlier answers are reused.

## Before you start

### Release files

- Both machines need files from the **same release**, from the GitHub
  **Releases** page under **Assets**: `rokorag-native-VERSION-win-x64.zip` for
  Windows, `rokorag-docker-VERSION-linux-amd64.tar` for Linux, and their
  `.sha256` files. The **Source code** downloads are not installers.

### Windows Native host

- Windows x64, and you can open PowerShell with **Run as administrator**. Setup
  automatically installs whichever x64 .NET 10 runtimes are missing (.NET Runtime
  and ASP.NET Core Runtime). Python, Docker and development tools are not needed.
- A Windows account to run Native: an ordinary local account (`.\username`) or a
  domain account (`DOMAIN\username`). A dedicated account is better than a
  personal one. Managed service accounts are not supported. Setup can create a
  missing local account.
- In Personal mode, everyone you later connect reads documents with this
  account's file permissions. Give it read access to the folders you will index,
  and nothing you do not want shared.
- The Linux host must be able to reach this machine on TCP ports 7444 and 7446.
  Port 7443 is used only on the Windows machine itself.

### Linux host

- x86_64 Ubuntu, Debian, Fedora or Rocky Linux with systemd, and an account that can use
  `sudo`. Docker runs on this machine; a remote Docker host is not supported.
- For a fresh install on a single filesystem, have 43 GiB free **after
  unpacking** the release. Setup credits existing Docker and containerd storage
  on reruns and reports the free space required on each filesystem. Allow
  additional space for index growth, extra models and backups. Check with
  `df -h / /var/lib/docker /var/lib/containerd` (and `sudo vgs` if the disk uses
  LVM): a large virtual disk does not guarantee a large root filesystem.
- Internet access to download packages and container images, and TCP access to
  the Windows Native host on ports 7444 and 7446.

### Server address and certificate

- The hostname or IP address people will use for the Console, for example
  `rokorag.example.com`. It must resolve from browsers, from the Linux host and
  from its containers. Browsers connect on port 443.
- How the server will get its HTTPS certificate. Setup offers three choices:
  - **ACME** (for example Let's Encrypt): needs a public DNS name, and either
    inbound port 80 or a Cloudflare DNS API token.
  - **Your own certificate**: a PEM certificate chain and key, or a PFX file,
    that covers the hostname.
  - **Generated** (not for production): setup creates the certificate and its
    own local certificate authority. Every computer that opens the Console must
    then trust that authority.

  See [HTTPS and certificates](https.md) for details of each choice.

### First administrator

- A username and email address for the first administrator. During setup you
  choose a temporary password of at least 14 characters; you change it at first
  sign-in.
- An authenticator app on a phone, for example Microsoft Authenticator or Google
  Authenticator. Sign-in requires it.

## Stage 1: Get the release files

1. **Any computer:** download both archives and their `.sha256` files from the
   release's **Assets**.
2. **Windows Native host:** in PowerShell, run
   `Get-FileHash .\rokorag-native-VERSION-win-x64.zip -Algorithm SHA256`.
   - You should see: the same hash as the first word of the ZIP's `.sha256` file.
3. **Windows Native host:** extract the ZIP to a folder of its own.
4. **Linux host:** in the folder holding both Linux files, run
   `sha256sum -c rokorag-docker-VERSION-linux-amd64.tar.sha256`.
   - You should see: `rokorag-docker-VERSION-linux-amd64.tar: OK`.
5. **Linux host:** the TAR has no top-level folder, so extract it into a new one:
   `mkdir rokorag && tar -xf rokorag-docker-VERSION-linux-amd64.tar -C rokorag`.

**Checkpoint:** the extracted Windows folder contains `setup.ps1`, and the Linux
`rokorag` folder contains `setup.sh`.

## Stage 2: Install Native on Windows

6. **Windows Native host:** open PowerShell with **Run as administrator** and go
   to the extracted folder.
7. Run `./setup.ps1`.
   - You should see: "Installing Native on Windows. Run setup.sh on the Linux
     Docker host, then paste a pairing code."
   - If you see "Setup needs administrator privileges to continue": close the
     window, open PowerShell with **Run as administrator**, and run it again.
8. At **Windows runtime account**, press Enter to use the account running setup,
   or enter `.\username` or `DOMAIN\username`.
9. In the Windows credential window, enter that account's password. Setup uses it
   only in memory to register the service. If the local account does not exist
   yet, answer **y** to "Create local runtime account … (without administrator
   membership)?".
10. When setup reports "Windows Firewall detected", choose
    **1. Configure Windows Firewall for RokoRAG (recommended)**. Choose **2** only
    if someone else manages the firewall; they must then allow the Linux host to
    reach Native on TCP 7444 and 7446.
    - You should see: "Verifying and starting Native (startup may take up to 60
      seconds)..." and then "Native is ready."
    - If setup reports "Native is already running": stop the process it names
      (in **Services** if it is a service), then press Enter.
    - If a warning says audit readiness requires administrator attention: correct
      the audit configuration as described in [Security audit](../operate/audit.md),
      then run setup again.

**Checkpoint:** "Windows installation is ready. Checking existing Docker
application pairings..." Setup continues straight into Stage 3.

## Stage 3: Create a pairing code

11. **Windows Native host:** review the URL in the **Change this URL** prompt.
    On first install, setup suggests the Windows hostname. If Linux can reach
    that URL, press Enter to keep it and answer **y** to issue a pairing token.
12. If Linux needs a different address, answer **y** at **Change this URL** and
    enter this machine's name or IP address as Linux reaches it, with port 7446,
    for example `https://winhost.example.com:7446`.
    - You should see: "Docker will connect to Native at: …" followed by the
      pairing code, a long line beginning `rokorag-pair:v3:`.
13. Keep this window open until Stage 4. The code expires after 30 minutes. Treat
    it like a password: do not email it or paste it into a chat.

**Checkpoint:** "Windows installation completed successfully." with the pairing
code shown above it.

If the code expires, see
[Create a new pairing code](../operate/native-pairing.md#create-a-new-pairing-code).

## Stage 4: Set up the Linux host

14. **Linux host:** in the `rokorag` folder, run `sudo ./setup.sh`.
    - You should see: setup install or check Docker Engine, Python 3.13 and uv,
      and start a single-node Docker Swarm. Your login account is not added to the
      `docker` group.
    - If you see "This release requires an x86_64 Docker host" or "Use the setup
      script matching your distribution": this machine does not meet the Linux
      requirements in "Before you start".
15. At **Public hostname or IP address**, enter the server address you chose.
16. At **How should RokoRAG obtain its HTTPS certificate?**, choose **1**, **2** or
    **3** and answer the follow-up questions, as described in
    [HTTPS and certificates](https.md#first-setup).
    - You should see: "Validating HTTPS certificate and hostname before
      deployment..." and then the Console address.
    - With choice **3**, setup also prints the location of `local-ca.pem`. You
      need that file in Stage 5.
17. At **Local staging directory** and **Export directory**, press Enter to accept
    the suggested backup folders, or enter others. Backups themselves are turned
    on later in the Console.
18. At **Chat identity mode [1/2/3]**, choose **1** (Single Windows user, which
    this documentation calls Personal mode) unless you are setting up Microsoft
    Entra or Okta. Then type `SINGLE USER` to confirm.
19. Read the summary, then answer **Continue? [Y/N]** with **Y**.
20. At **Paste the Native pairing code (input hidden)**, paste the code from
    Stage 3 and press Enter. Nothing appears while you paste.
    - You should see: "Checking pairing code…", "Connecting to Native…" and
      later "Native connection verified from Docker".
    - If you see "Pairing failed": check that the code is complete and less than
      30 minutes old, that this host can resolve the Windows address, and that
      ports 7444 and 7446 are open. Paste another code to retry.
21. Answer the processing questions. If unsure, answer **N** to
    **Enable Docling audio transcription? [y/N]** and **Configure local GPUs? [y/N]**
    (documents are then processed on the CPU), and press Enter to accept the
    suggested capacity numbers.
22. At "Ready to deploy", answer **Continue? [Y/N]** with **Y**. Setup now gets the
    container images, prepares the encrypted database and starts the services.
    This can take a while on the first run.
23. When asked, create the first administrator: **Administrator username**,
    **Administrator email**, then **Temporary administrator password** twice
    (at least 14 characters).
    - You should see: "Administrator account is ready. Sign in at https://…".

**Checkpoint:** "RokoRAG Linux setup complete. Native access, application
services, Native certificate renewal timer, and Console URL verified."

On later Linux setup runs, enter **y** at the Docling audio prompt to install the transcription service,
**n** to omit it, or press **Enter** to keep your saved choice. Select **Transcribe audio files**
in the Console to use the installed service.
Setup also shows your other saved choices and asks before changing them, for
example **Change HTTPS/SSL settings? [y/N]**. If the Native connection check fails
then, it offers: **1. Verify connection / retry**, **2. Change Native
hostname/IP**, **3. Enter a new pairing code**, **4. Stop setup**.

During fresh administrator setup, enter an identifying name for this instance,
such as **RokoRAG vm1**. Keycloak uses that name for new authenticator entries.

## Stage 5: Sign in for the first time

24. **Workstation:** if you chose a generated certificate, first make this
    computer trust it: see
    [Trust a generated certificate](https.md#trust-a-generated-certificate-on-a-workstation).
25. Open the Console address that setup printed, in a browser.
    - You should see: **Sign in to RokoRAG** with a **Sign in** button, and no
      certificate warning.
    - If you see **Finish server setup**: Stage 4 has not finished. Complete it,
      then refresh the page.
26. Select **Sign in** and enter the administrator username and temporary
    password.
27. When asked, choose your new password (at least 14 characters).
28. Scan the QR code with your authenticator app, enter the code it shows,
    and submit. For example, the entry for the `admin` account on
    **RokoRAG vm1** will use **RokoRAG vm1** as its issuer.

**Checkpoint:** the Console **Dashboard** opens, with tiles that include
**Chat clients**.

## After installation

To rename an instance, select the **rokorag** realm in Keycloak and edit
**Realm settings → General → Display name**. New pairings use the updated
name. Entries already on a phone keep the name they were paired with.

### Where things are

| Machine | What | Where |
| --- | --- | --- |
| Linux host | Settings, saved choices and the paired identity | `/var/lib/rokorag/installations/rokorag` |
| Linux host | Maintenance code and its Python environment | `/opt/rokorag` |
| Linux host | Start, stop, restart, reset and restore commands | `/opt/rokorag/*.sh`; see [Start, stop and reset](../operate/lifecycle.md) |
| Linux host | Hourly maintenance that renews Native certificates | `rokorag-maintain-rokorag.timer` |
| Windows Native host | Native program files | `C:\Program Files\RokoRAG\Native` |
| Windows Native host | Native identity and data | `C:\ProgramData\RokoRAG\WinAgent` |
| Windows Native host | Pairing, start, stop and uninstall helpers | `C:\Program Files\RokoRAG` |

Keep the downloaded archives: you need them to rerun setup or repair the
installation. The extracted folders can be deleted. Do not delete Docker data
volumes to fix certificate or pairing problems.

To check the maintenance timer:

```bash
sudo systemctl status rokorag-maintain-rokorag.timer --no-pager
sudo journalctl -u rokorag-maintain-rokorag.service --no-pager -n 50
```

### Keep in mind

- **Runtime account password:** Windows does not update a service's stored
  password when the account's password changes. After changing it, run
  `./setup.ps1` again with the same account, or Native may not start after the
  next restart.
- **Generated certificates** do not renew themselves. Replace them before they
  expire; see [HTTPS and certificates](https.md).

### Next steps

See [How can I…](../how-can-i.md) for connecting chat clients, adding watched
folders, choosing models and setting up backups.

## Options

### Install images from another registry or mirror

By default the Linux release pulls RokoRAG's images from the registry recorded
in the release. To use a mirror that holds the same images, run:

```bash
sudo ./setup.sh --image-repository-prefix registry.example.com:5001/rokorag
```

Setup saves this choice for later runs. The Docker engine must trust that
registry's TLS certificate and be logged in to it if required. Image digests are
unchanged, so the mirror must hold exactly the same images.

### Release compatibility

Native and the Docker application must come from the same release. Linux setup
checks Native's version over the paired connection and stops if they do not
match. To update, see [Update to a new release](../operate/update.md).
