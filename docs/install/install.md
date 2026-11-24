# Install RokoRAG

Build once, install the Windows Native ZIP and Linux Docker TAR from the same release. End users do not need Go, the .NET SDK,
or a source checkout. The supported protocol 3 topology is a Windows Native service
and a separate Linux Docker host (a Hyper-V Linux VM is suitable). WSL and macOS
installation paths are deferred while this topology is validated.

1. Extract the matching platform archive on each host.
2. On Windows, open PowerShell **as Administrator** and run `./setup.ps1`.
   Choose the Native service account and provide its password through the Windows
   credential prompt. Setup installs Native and configures its firewall rules.
3. In that elevated Windows session, create a pairing code:

   ```powershell
   ./scripts/create-pairing-code.ps1 -agentendpoint https://windows-host:7446
   ```

   Use a name or address reachable from Linux. The code expires after 30 minutes;
   treat it as a password. It is displayed only in this administrator session.

   After installation, this helper is also available at
   `C:\Program Files\RokoRAG\scripts\create-pairing-code.ps1`.
4. On Linux, run `sudo ./setup.sh`. Setup installs/checks Docker Engine, Python
   3.13 and uv, initializes the single-node Swarm, and asks for the pairing code.
   Paste it at the hidden-input prompt. Do not put it in a command argument.
5. Let setup prepare images, initialize the database, and start the application.
   If a later step fails, rerun the same command. Completed enrollment is reused.

Linux setup runs as root and does not add the login account to the Docker group.
The Linux host needs TCP access to Windows ports 7444 and 7446. Windows management
port 7443 stays on loopback. Gateway-to-Native traffic uses mutually authenticated TLS;
no public or operating-system-wide CA installation is required.

The Linux installation's settings and durable identity live under
`/var/lib/rokorag/installations/rokorag`. Its maintenance code and Python environment
live under `/opt/rokorag`. Extracted installation media may be removed after a
successful installation. Retain the platform archives for subsequent setup or application updates.

For builds, see [build/README.md](../../server/build/README.md). For platform prerequisites and
service accounts, see [Platform setup](platform-setup.md). For the trust model,
certificate maintenance, replacement, and recovery, see
[Native pairing protocol 3](../operate/native-pairing.md).

Protocol 3 uses a single application gateway. Install matching releases;
old SPIRE bundles and file tokens are incompatible. Re-pairing does not require
removing PostgreSQL, indexed documents, or other application data volumes.
