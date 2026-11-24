# Windows installation prerequisites

Protocol 3 installs **Native only on Windows**, with Docker on a separate Linux
host or Linux VM. Run the release bundle's `./setup.ps1` as Administrator.

- Use the compiled Native executable from the same release as the Docker bundle.
- Supply an ordinary local or domain runtime account through setup's secure
  credential prompt. A dedicated account is preferable to a personal account.
- The Native bundle requires the machine-wide x64 .NET 10 ASP.NET Core runtime; setup installs it if missing. No SDK or Go compiler is required.
- Python 3.13 and uv are needed on the Linux deployment host, not the Native-only
  Windows machine. Linux setup installs them.
- Allow inbound TCP 7444/7446 from the intended network. Setup offers managed
  rules on all network profiles or external firewall management. TCP 7443 stays local.
- After Native starts, create a code in elevated PowerShell:
  `./scripts/create-pairing-code.ps1 -agentendpoint https://windows-host:7446`.
  Paste it into Linux setup's hidden-input prompt. No file transfer is needed.

Windows does not update stored service credentials when an ordinary account's
password changes. Rerun elevated setup with the same runtime account to update
those credentials. Otherwise the service may fail to start after restart.

See [Platform setup](platform-setup.md) and [Native pairing](../operate/native-pairing.md).
One-machine WSL installation is deferred; this guide replaces the old requirement
to install Python/uv/WSL/Docker under a Windows deployment account.
